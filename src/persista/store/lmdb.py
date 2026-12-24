r"""Provide an LMDB-backed implementation of ``BaseStore``."""

from __future__ import annotations

__all__ = ["LmdbStore"]

import logging
from itertools import islice
from typing import TYPE_CHECKING, Any

from coola.display import MultilineDisplayMixin
from coola.utils.path import sanitize_path

from persista.store.base import BaseStore
from persista.store.encoding import encode_key, encode_keys, payload_to_bytes
from persista.utils.imports import check_lmdb, is_lmdb_available

if TYPE_CHECKING:
    from collections.abc import Iterator
    from os import PathLike
    from pathlib import Path

    from persista.store.codec import Codec
    from persista.store.types import Payload, Plan

if TYPE_CHECKING or is_lmdb_available():
    import lmdb
else:  # pragma: no cover
    from persista.utils.fallback.lmdb import lmdb

logger: logging.Logger = logging.getLogger(__name__)

_DEFAULT_MAP_SIZE = 1024**3  # 1 GiB

# The longest key, in bytes, that LMDB accepts as it is usually built.
_MAX_KEY_SIZE = 511


class LmdbStore(BaseStore, MultilineDisplayMixin):
    r"""An LMDB-backed key-value store.

    LMDB is an embedded, memory-mapped key-value database kept in a
    directory, so unlike Redis this store needs no server process. A
    value is kept as the payload of the codec: with the default
    :class:`~persista.store.JsonCodec`, as UTF-8 JSON that any LMDB
    client can read; with a :class:`~persista.store.PickleCodec`, as
    opaque bytes that keep Python types. :meth:`filter` reads and decodes
    every value, since LMDB cannot query inside the values.

    A key has 1 to 511 bytes once encoded in UTF-8, and must be valid
    Unicode (no lone surrogate). Every method that takes a key raises
    ``ValueError`` for another key, such as the empty string, before
    anything is read or written.

    A write runs in one LMDB write transaction, so a write of several
    keys is atomic, and a write with ``on_conflict`` set to ``"raise"``,
    ``"skip"`` or ``"merge"`` is atomic against the other writers of the
    environment, including other processes. A write waits, without time
    limit, for the write transaction of another process.

    An environment does not record its codec: reading it with the other
    codec raises a decoding error, so open it with the codec that wrote
    it.

    LMDB cannot open the same path twice in one process: opening a second
    store of a path raises ``lmdb.Error`` while the first one is open.
    Share one store instead.

    An iteration reads one batch after the last key of the previous one,
    in the order of the bytes of the keys (keyset pagination), so it keeps
    only one batch in memory. A key that is present during the whole
    iteration is yielded exactly once; a key written during the iteration
    after its position is yielded too.

    The async methods run in a worker thread of the store.

    Args:
        path: The directory of the LMDB environment. Opening the store
            creates it, with its parents, if it does not exist (unless
            ``read_only``).
        codec: The codec of the values, a
            :class:`~persista.store.JsonCodec` (default) or a
            :class:`~persista.store.PickleCodec`. Decoding a pickle
            payload can execute arbitrary code: only use it with a
            trusted environment.
        map_size: The maximum size in bytes of the memory map, i.e. the
            upper bound on the total size of the environment (keys and
            values combined). Passed to ``lmdb.open``.
        read_only: If ``True``, open an existing environment read-only.
            No file or directory is created: opening raises
            ``FileNotFoundError`` if the data file or the lock file is
            missing. An environment without a lock file (e.g. a copy) can
            be opened with ``lock=False``, if no process writes it.
        **kwargs: Additional keyword arguments to pass to
            ``lmdb.open``.

    Raises:
        RuntimeError: If the ``lmdb`` package is not installed.
        ValueError: If the codec is not supported, or if ``readonly`` or
            ``create`` is given (use ``read_only``).

    Example:
        ```pycon
        >>> import tempfile
        >>> from persista.store import LmdbStore
        >>> with tempfile.TemporaryDirectory() as tmpdir, LmdbStore(tmpdir) as store:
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

        A pickle codec keeps Python types, and a read-only store reads an
        existing environment:

        ```pycon
        >>> import tempfile
        >>> from persista.store import LmdbStore, PickleCodec
        >>> with tempfile.TemporaryDirectory() as tmpdir:
        ...     with LmdbStore(tmpdir, codec=PickleCodec()) as store:
        ...         store.set("1", {"tags": {"python"}})
        ...     with LmdbStore(tmpdir, codec=PickleCodec(), read_only=True) as store:
        ...         store.get("1")
        ...
        {'tags': {'python'}}

        ```
    """

    def __init__(
        self,
        path: str | PathLike[str],
        *,
        codec: Codec | None = None,
        map_size: int = _DEFAULT_MAP_SIZE,
        read_only: bool = False,
        **kwargs: Any,
    ) -> None:
        check_lmdb()
        managed = sorted({"create", "readonly"} & kwargs.keys())
        if managed:
            msg = f"Use read_only: LmdbStore does not accept {managed}"
            raise ValueError(msg)
        super().__init__(codec=codec, read_only=read_only)
        self._path = sanitize_path(path)
        self._map_size = map_size
        self._kwargs = kwargs
        self._env: lmdb.Environment | None = None

    @property
    def path(self) -> Path:
        r"""The path of the LMDB environment."""
        return self._path

    @property
    def environment(self) -> lmdb.Environment:
        r"""Return the underlying LMDB environment.

        This is not part of the regular store API. It is meant for
        debugging or running specific commands. The store must be open.

        Raises:
            RuntimeError: If the store is not open.
        """
        if self._env is None:
            msg = f"{type(self).__name__} is not open."
            raise RuntimeError(msg)
        return self._env

    ######################
    #     Primitives     #
    ######################

    def _open(self) -> None:
        check_lmdb()
        kwargs: dict[str, Any] = dict(self._kwargs)
        if self._read_only:
            _validate_environment_files(
                self._path, subdir=kwargs.get("subdir", True), lock=kwargs.get("lock", True)
            )
            kwargs |= {"readonly": True, "create": False}
        elif kwargs.get("subdir", True):
            self._path.mkdir(parents=True, exist_ok=True)
        else:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        self._env = lmdb.open(str(self._path), map_size=self._map_size, **kwargs)

    def _close(self) -> None:
        if self._env is None:
            return
        logger.info("Closing LMDB environment at %s", self._path)
        self._env.close()
        self._env = None

    def _get_many(self, keys: list[str]) -> dict[str, Payload]:
        # The shortest path for the most frequent read.
        if len(keys) == 1:
            key = keys[0]
            raw_key = _encode_key(key)
            with self.environment.begin() as txn:
                payload = txn.get(raw_key)
            return {} if payload is None else {key: payload}
        # Every key is checked before the first one is read.
        raw_keys = _encode_keys(keys)
        with self.environment.begin() as txn:
            return {
                key: payload
                for key, payload in zip(keys, map(txn.get, raw_keys), strict=True)
                if payload is not None
            }

    def _put_many(self, items: dict[str, Payload]) -> None:
        # Encoded before the transaction, which blocks the other writers.
        rows = [(_encode_key(key), payload_to_bytes(payload)) for key, payload in items.items()]
        with self.environment.begin(write=True) as txn:
            for raw_key, raw in rows:
                txn.put(raw_key, raw)
        logger.debug("Added/replaced %d key-value pair(s)", len(items))

    def _update(self, keys: list[str], plan: Plan) -> None:
        encoded = {key: _encode_key(key) for key in keys}
        # LMDB has one write transaction at a time, in every process, so
        # nothing can change the keys between the read and the write.
        with self.environment.begin(write=True) as txn:
            existing: dict[str, Payload] = {}
            for key, raw_key in encoded.items():
                if (payload := txn.get(raw_key)) is not None:
                    existing[key] = payload
            for key, payload in plan(existing).items():
                txn.put(encoded[key], payload_to_bytes(payload))

    def _delete_many(self, keys: list[str]) -> None:
        raw_keys = _encode_keys(keys)
        with self.environment.begin(write=True) as txn:
            for raw_key in raw_keys:
                txn.delete(raw_key)

    def _clear(self) -> None:
        env = self.environment
        database = env.open_db()
        with env.begin(write=True) as txn:
            txn.drop(database, delete=False)

    def _count(self) -> int:
        with self.environment.begin() as txn:
            return txn.stat()["entries"]

    def _contains_many(self, keys: list[str]) -> set[str]:
        encoded = [(key, _encode_key(key)) for key in keys]
        # A cursor finds a key without copying its value.
        with self.environment.begin() as txn, txn.cursor() as cursor:
            return {key for key, raw_key in encoded if cursor.set_key(raw_key)}

    def _iter_batches(self, batch_size: int) -> Iterator[dict[str, Payload]]:
        # No transaction is kept open between two batches: a transaction
        # belongs to its thread, and an old read transaction prevents LMDB
        # from reusing the space of the deleted values.
        after = None
        while rows := self._read_page(after, batch_size, values=True):
            after = rows[-1][0]
            yield {raw_key.decode(): payload for raw_key, payload in rows}

    def _iter_key_batches(self, batch_size: int) -> Iterator[list[str]]:
        # As _iter_batches, without reading the values.
        after = None
        while raw_keys := self._read_page(after, batch_size, values=False):
            after = raw_keys[-1]
            yield [raw_key.decode() for raw_key in raw_keys]

    ###########################
    #     Template helpers    #
    ###########################

    def _read_page(self, after: bytes | None, size: int, *, values: bool) -> list[Any]:
        r"""Read the entries that follow a key, in the order of the bytes
        of the keys, in one read transaction.

        Args:
            after: The last key of the previous page, which can have been
                deleted since, or ``None`` to start at the first key.
            size: The maximum number of entries.
            values: Whether to read the values.

        Returns:
            The ``(key, payload)`` pairs if ``values``, else the keys, as
            LMDB keeps them. Empty after the last key.
        """
        with self.environment.begin() as txn, txn.cursor() as cursor:
            if after is None:
                found = cursor.first()
            else:
                # The first key that is greater than or equal to it.
                found = cursor.set_range(after)
                if found and cursor.key() == after:
                    found = cursor.next()
            if not found:
                return []
            return list(islice(cursor.iternext(values=values), size))

    def _location(self) -> dict[str, Any]:
        return {"path": str(self._path)}


def _encode_key(key: str) -> bytes:
    r"""Encode a key as LMDB keeps it.

    Args:
        key: The key.

    Returns:
        The key in UTF-8.

    Raises:
        ValueError: If the key contains a lone surrogate, or if it does not
            have 1 to 511 bytes.
    """
    encoded = encode_key(key, store="LmdbStore")
    if not 0 < len(encoded) <= _MAX_KEY_SIZE:
        msg = (
            f"A key of LmdbStore must have 1 to {_MAX_KEY_SIZE} UTF-8 bytes, "
            f"not {len(encoded)}: {key[:50]!r}"
        )
        raise ValueError(msg)
    return encoded


def _encode_keys(keys: list[str]) -> list[bytes]:
    r"""Encode several keys as LMDB keeps them.

    Args:
        keys: The keys.

    Returns:
        The keys in UTF-8, in the same order.

    Raises:
        ValueError: If a key contains a lone surrogate, or if it does not
            have 1 to 511 bytes.
    """
    encoded = encode_keys(keys, store="LmdbStore")
    # Fast path: check all the keys at once.
    if all(encoded) and max(map(len, encoded), default=0) <= _MAX_KEY_SIZE:
        return encoded
    # A key is invalid: check them one by one to report it.
    return [_encode_key(key) for key in keys]


def _validate_environment_files(path: Path, *, subdir: bool, lock: bool) -> None:
    r"""Check that opening an LMDB environment would create no file.

    LMDB creates a missing lock file, even for a read-only environment.

    Args:
        path: The path of the environment.
        subdir: Whether ``path`` is the directory of the environment. If
            not, it is its data file.
        lock: Whether the environment uses its lock file.

    Raises:
        FileNotFoundError: If the data file is missing, or if the lock
            file is used and missing.
    """
    if subdir:
        data_file, lock_file = path / "data.mdb", path / "lock.mdb"
    else:
        data_file, lock_file = path, path.with_name(f"{path.name}-lock")
    if not data_file.is_file():
        msg = f"No LMDB environment to read: {str(data_file)!r} does not exist"
        raise FileNotFoundError(msg)
    if lock and not lock_file.is_file():
        msg = (
            f"The lock file {str(lock_file)!r} does not exist, and a read-only store does not "
            "create it. Pass lock=False if no process writes the environment."
        )
        raise FileNotFoundError(msg)
