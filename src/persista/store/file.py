r"""Provide a file-based implementation of ``BaseStore``, one file per
value.

The name of a file is the key, percent-encoded, followed by the
extension of the codec. The upper-case letters of a key are also
percent-encoded, so two keys never differ only by the case of their file
names, which some file systems ignore.

Every write takes an exclusive lock (``fcntl.flock``) on the file
``.persista.lock`` of the directory, except on Windows, which has no
``fcntl``.
"""

from __future__ import annotations

__all__ = ["FileStore"]

import contextlib
import logging
import os
import re
import sys
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote
from uuid import uuid4

from coola.display import MultilineDisplayMixin
from coola.utils.batching import batchify
from coola.utils.path import sanitize_path

from persista.store.base import BaseStore

if sys.platform != "win32":
    import fcntl

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from os import PathLike
    from pathlib import Path

    from persista.store.codec import Codec
    from persista.store.types import Payload, Plan

logger: logging.Logger = logging.getLogger(__name__)

# The file of the lock of a directory. It is not the file of a key,
# because no codec can have the extension ".lock".
_LOCK_FILE_NAME = ".persista.lock"

# The endings of the extensions that a codec cannot share: the files of
# these codecs, the temporary files or the lock file would look like its
# own.
_RESERVED_EXTENSIONS = (".json", ".pkl", ".tmp", ".lock")

# The longest file name, in bytes, that the common file systems accept.
# The names are ASCII, so it is also a number of characters.
_MAX_FILE_NAME_LENGTH = 255

# An escape of a quoted key (group 1 empty), or an upper-case letter.
_ESCAPE_OR_UPPER = re.compile(r"%..|([A-Z])")


class FileStore(BaseStore, MultilineDisplayMixin):
    r"""A key-value store that keeps each value in its own file of a
    directory.

    With the default :class:`~persista.store.JsonCodec`, a file holds
    JSON and has the extension ``.json``, so any JSON tool can read it.
    With a :class:`~persista.store.PickleCodec`, it holds opaque bytes,
    which keep Python types, and has the extension ``.pkl``. The stores
    of the two codecs ignore the files of each other.

    The name of a file is the key encoded with
    :func:`urllib.parse.quote`, so keys containing characters like ``/``
    or ``..`` cannot escape the directory. The upper-case ASCII letters
    are encoded too (``User:1`` is kept in ``%55ser%3A1.json``), so two
    keys never differ only by the case of their file names.

    The name of a file, with its extension, has at most 255 characters,
    and every method that takes a key raises ``ValueError`` for a key
    whose name is longer, before anything is read or written. With JSON,
    this allows 250 characters among ``a-z``, ``0-9`` and ``_.-~``, but
    only 83 upper-case letters or 41 ``é``, since an encoded byte takes 3
    characters. A key must also be valid Unicode (no lone surrogate). A
    file system with a lower limit raises ``OSError``.

    Only the files whose name is the encoding of a key belong to the
    store: the other files of the directory are never listed, counted or
    deleted. A file system that ignores case does not distinguish such a
    file from the file of a key that differs by case only: do not keep a
    file such as ``User.json`` in the directory, which the methods that
    take the key ``user`` would use.

    Each file is written to a temporary file first, and then renamed, so
    a reader never sees a partial value. A write of several keys is atomic
    per file only.

    Every write holds an exclusive ``fcntl.flock`` on the file
    ``.persista.lock`` of the directory, so ``on_conflict`` set to
    ``"raise"``, ``"skip"`` or ``"merge"`` is atomic against the other
    instances and processes that write the directory with a
    ``FileStore``. Reads take no lock. The lock is advisory: it does not
    stop other programs. It is not reliable on every network file system,
    and there is none on Windows, where these writes are atomic within
    one instance only.

    The async methods run in a worker thread of the store.

    Args:
        path: The directory where the files are kept. Opening the store
            creates it, with its parents, if it does not exist.
        codec: The codec of the values, a
            :class:`~persista.store.JsonCodec` by default. The extension of
            the files is ``.<name>`` of the codec (``.pkl`` for
            ``pickle``). Decoding a pickle payload can execute arbitrary
            code: only use it with a trusted directory.
        read_only: If ``True``, every write raises ``PermissionError``,
            and opening the store raises ``FileNotFoundError`` if the
            directory does not exist, instead of creating it.

    Raises:
        NotADirectoryError: If ``path`` exists and is not a directory.
        ValueError: If the name of the codec is invalid, or if its
            extension ends like that of another codec.

    Example:
        ```pycon
        >>> import tempfile
        >>> from persista.store import FileStore
        >>> with tempfile.TemporaryDirectory() as tmpdir, FileStore(tmpdir) as store:
        ...     store.set_many(
        ...         {
        ...             "1": {
        ...                 "title": "Intro to Python",
        ...                 "author": "Alice",
        ...                 "category": "Programming",
        ...             },
        ...             "2": {
        ...                 "title": "Advanced Python",
        ...                 "author": "Alice",
        ...                 "category": "Programming",
        ...             },
        ...             "3": {"title": "History of Rome", "author": "Bob", "category": "History"},
        ...         }
        ...     )
        ...     len(store.filter(author="Alice"))
        ...
        2

        ```

        A pickle codec keeps Python types:

        ```pycon
        >>> import tempfile
        >>> from persista.store import FileStore, PickleCodec
        >>> with (
        ...     tempfile.TemporaryDirectory() as tmpdir,
        ...     FileStore(tmpdir, codec=PickleCodec()) as store,
        ... ):
        ...     store.set("1", {"tags": ("python", "intro")})
        ...     store.get("1")
        ...
        {'tags': ('python', 'intro')}

        ```
    """

    def __init__(
        self,
        path: str | PathLike[str],
        *,
        codec: Codec | None = None,
        read_only: bool = False,
    ) -> None:
        super().__init__(codec=codec, read_only=read_only)
        self._extension = _file_extension(self._codec.name)
        self._path = sanitize_path(path)
        if self._path.exists() and not self._path.is_dir():
            msg = f"path must be a directory: {self._path}"
            raise NotADirectoryError(msg)

    @property
    def path(self) -> Path:
        r"""The directory where the files are kept."""
        return self._path

    ######################
    #     Primitives     #
    ######################

    def _open(self) -> None:
        if not self._read_only:
            self._path.mkdir(parents=True, exist_ok=True)
        elif not self._path.is_dir():
            msg = f"No FileStore directory to read at {self._path}"
            raise FileNotFoundError(msg)

    def _close(self) -> None:
        pass

    def _get_many(self, keys: list[str]) -> dict[str, Payload]:
        payloads: dict[str, Payload] = {}
        # Every name is built, and so checked, before a file is read.
        for key, name in self._file_names(keys).items():
            file_path = os.path.join(self._path, name)  # noqa: PTH118
            try:
                with open(file_path, "rb") as file:  # noqa: PTH123
                    payloads[key] = file.read()
            except OSError:
                # A missing file, or a directory, is a missing key.
                if os.path.isfile(file_path):  # noqa: PTH113
                    raise
        return payloads

    def _put_many(self, items: dict[str, Payload]) -> None:
        # Every name is built, and so checked, before anything is written.
        names = self._file_names(list(items))
        with _lock_directory(self._path):
            self._write_files(names, items)

    def _update(self, keys: list[str], plan: Plan) -> None:
        # _get_many checks the names, so that a key that cannot be a file
        # name is reported before a conflict.
        with _lock_directory(self._path):
            if items := plan(self._get_many(keys)):
                self._write_files(self._file_names(list(items)), items)

    def _delete_many(self, keys: list[str]) -> None:
        names = self._file_names(keys)
        with _lock_directory(self._path):
            for name in names.values():
                (self._path / name).unlink(missing_ok=True)

    def _clear(self) -> None:
        with _lock_directory(self._path):
            for key in self._list_keys():
                (self._path / _encode_file_name(key, self._extension)).unlink(missing_ok=True)

    def _count(self) -> int:
        return len(self._list_keys())

    def _contains_many(self, keys: list[str]) -> set[str]:
        return {
            key
            for key, name in self._file_names(keys).items()
            if os.path.isfile(os.path.join(self._path, name))  # noqa: PTH113, PTH118
        }

    def _iter_batches(self, batch_size: int) -> Iterator[dict[str, Payload]]:
        # A snapshot of the file names: the directory can change between
        # two batches.
        for keys in batchify(self._list_keys(), size=batch_size):
            # A key deleted since the snapshot is skipped.
            if batch := self._get_many(list(keys)):
                yield batch

    def _iter_key_batches(self, batch_size: int) -> Iterator[list[str]]:
        # As _iter_batches, without reading the files.
        for keys in batchify(self._list_keys(), size=batch_size):
            found = self._contains_many(list(keys))
            if batch := [key for key in keys if key in found]:
                yield batch

    ###########################
    #     Template helpers    #
    ###########################

    def _file_names(self, keys: list[str]) -> dict[str, str]:
        r"""Return the file name of each key.

        Args:
            keys: The keys. It can contain duplicates.

        Returns:
            The file name of each key, in the order of the keys.

        Raises:
            ValueError: If a key cannot be a file name.
        """
        return {key: _encode_file_name(key, self._extension) for key in keys}

    def _write_files(self, names: dict[str, str], items: dict[str, Payload]) -> None:
        r"""Write the files of some keys, with the lock of the directory
        held by the caller.

        Args:
            names: The file name of each key of ``items``.
            items: The payload of each key.

        Raises:
            OSError: If a file cannot be written.
        """
        for key, payload in items.items():
            _write_file(self._path / names[key], payload)
        logger.debug("Added/replaced %d key-value pair(s)", len(items))

    def _list_keys(self) -> list[str]:
        r"""List the keys of the files of the directory.

        Returns:
            The keys, in the order of the directory.
        """
        with os.scandir(self._path) as entries:
            return [
                key
                for entry in entries
                if (key := _decode_file_name(entry.name, self._extension)) is not None
                and entry.is_file()
            ]

    def _display_fields(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"path": str(self._path), "closed": self.closed}
        if self._codec.name != "json":
            kwargs["codec"] = self._codec
        if self._read_only:
            kwargs["read_only"] = True
        return kwargs


def _file_extension(name: str) -> str:
    r"""Return the extension of the files of a codec.

    Args:
        name: The name of the codec.

    Returns:
        ``".pkl"`` for ``"pickle"``, so that existing files are read, else
        ``".<name>"``.

    Raises:
        ValueError: If the extension ends like the one of another codec or
            of the temporary files, whose files the store would list.
    """
    if name == "pickle":
        return ".pkl"
    if name != "json" and (extension := f".{name}").endswith(_RESERVED_EXTENSIONS):
        msg = f"FileStore cannot use a codec named {name!r}: its extension {extension!r} is taken"
        raise ValueError(msg)
    return f".{name}"


def _encode_file_name(key: str, extension: str) -> str:
    r"""Return the name of the file of a key.

    Args:
        key: The key.
        extension: The extension of the file, with its dot.

    Returns:
        The percent-encoded key, whose only upper-case letters are the
        hexadecimal digits of the escapes, followed by the extension.

    Raises:
        ValueError: If the key contains a lone surrogate, or if the name
            is longer than 255 characters.
    """
    try:
        quoted = quote(key, safe="")
    except UnicodeEncodeError as exc:
        msg = f"A key of FileStore must be valid Unicode, but it has a lone surrogate: {key!r}"
        raise ValueError(msg) from exc
    name = _ESCAPE_OR_UPPER.sub(_escape_upper, quoted) + extension
    if len(name) > _MAX_FILE_NAME_LENGTH:
        msg = (
            f"The key is too long for FileStore: its file name would have {len(name)} "
            f"characters, more than {_MAX_FILE_NAME_LENGTH}: {key[:50]!r}..."
        )
        raise ValueError(msg)
    return name


def _escape_upper(match: re.Match[str]) -> str:
    r"""Percent-encode an upper-case letter, and keep an escape.

    Args:
        match: A match of an escape, or of an upper-case letter (in the
            first group).

    Returns:
        The escape of the letter, or the matched escape.
    """
    letter = match[1]
    return match[0] if letter is None else f"%{ord(letter):02X}"


def _decode_file_name(name: str, extension: str) -> str | None:
    r"""Return the key of a file name.

    Args:
        name: The name of a file.
        extension: The extension of the files of the store, with its dot.

    Returns:
        The key, or ``None`` if the name is not the name of the file of a
        key.
    """
    if not name.endswith(extension):
        return None
    key = unquote(name.removesuffix(extension))
    # Only one name per key: a name with another encoding is not listed.
    with contextlib.suppress(ValueError):
        if _encode_file_name(key, extension) == name:
            return key
    return None


@contextlib.contextmanager
def _lock_directory(path: Path) -> Generator[None]:
    r"""Hold an exclusive lock on a directory, against the other holders
    of this lock: threads, instances and processes.

    The lock is an ``fcntl.flock`` on the file ``.persista.lock`` of the
    directory, which is created if needed and never removed. It is not
    reentrant. On Windows, no lock is taken.

    Args:
        path: The directory.

    Yields:
        Nothing, once the lock is held.

    Raises:
        OSError: If the lock file cannot be opened or locked, for example
            if the directory does not exist.
    """
    if sys.platform == "win32":
        yield
        return
    lock_path = path / _LOCK_FILE_NAME
    try:
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o666)
    except PermissionError:
        # The lock file of another user: locking it needs no write access.
        descriptor = os.open(lock_path, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        # Closing the file releases the lock.
        os.close(descriptor)


def _write_file(path: Path, payload: Payload) -> None:
    r"""Write a file atomically: a reader sees the old content or the new
    one.

    Args:
        path: The file to write.
        payload: The content. A ``str`` is written in UTF-8.

    Raises:
        OSError: If the file cannot be written. The old content is kept.
    """
    data = payload.encode() if isinstance(payload, str) else payload
    # Not derived from the name of the file, whose length can be at the
    # limit, and without the extension of a store, so it is never listed.
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        with open(temporary, "xb") as file:  # noqa: PTH123
            file.write(data)
        os.replace(temporary, path)  # noqa: PTH105
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
