from __future__ import annotations

import fcntl
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from persista.store import FileStore, JsonCodec, PickleCodec
from persista.store.file import (
    _ESCAPE_OR_UPPER,
    _decode_file_name,
    _encode_file_name,
    _escape_upper,
    _file_extension,
    _lock_directory,
    _write_file,
)
from persista.store.plan import build_plan

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from persista.store import Codec


class CustomCodec(JsonCodec):
    r"""A codec with a name that no URI scheme has."""

    name = "custom"


@pytest.fixture
def store(tmp_path: Path) -> Generator[FileStore, None, None]:
    with FileStore(tmp_path / "data") as store:
        yield store


@pytest.fixture
def filled_store(store: FileStore) -> FileStore:
    store._put_many({"1": '{"a": 1}', "2": '{"a": 2}', "3": '{"a": 3}'})
    return store


PAYLOADS = {"1": b'{"a": 1}', "2": b'{"a": 2}', "3": b'{"a": 3}'}


def file_names(store: FileStore) -> list[str]:
    r"""Return the names of the files of the directory of a store."""
    return list_directory(store.path)


def list_directory(path: Path) -> list[str]:
    r"""Return the sorted names of the files of a directory, without the
    lock file."""
    return sorted(file.name for file in path.iterdir() if file.name != ".persista.lock")


###############################
#     Tests for FileStore     #
###############################


# --- constructor ---


def test_init_makes_path_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert FileStore("data").path == (tmp_path / "data").resolve()


def test_init_does_not_create_directory(tmp_path: Path) -> None:
    FileStore(tmp_path / "data")
    assert not (tmp_path / "data").exists()


def test_init_path_that_is_a_file(tmp_path: Path) -> None:
    path = tmp_path / "data"
    path.write_text("not a directory")
    with pytest.raises(NotADirectoryError, match=r"path must be a directory"):
        FileStore(path)


def test_init_options_are_keyword_only(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match=r"positional argument"):
        FileStore(tmp_path, PickleCodec())


def test_init_unknown_option(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match=r"unexpected keyword argument"):
        FileStore(tmp_path, indent=2)


def test_init_custom_codec_gives_the_extension(tmp_path: Path) -> None:
    with FileStore(tmp_path, codec=CustomCodec()) as store:
        store.set("a", {"x": 1})
        assert (file_names(store), store.get("a")) == (["a.custom"], {"x": 1})


@pytest.mark.parametrize("name", ["a.b", "tar.gz", "lock", "pkl", "tmp"])
def test_init_codec_with_a_refused_name(tmp_path: Path, name: str) -> None:
    codec = CustomCodec()
    codec.name = name
    with pytest.raises(ValueError, match=r"FileStore cannot use a codec named"):
        FileStore(tmp_path, codec=codec)


@pytest.mark.parametrize(("codec", "name"), [(JsonCodec(), "a.json"), (PickleCodec(), "a.pkl")])
def test_codec_gives_the_extension(tmp_path: Path, codec: Codec, name: str) -> None:
    with FileStore(tmp_path, codec=codec) as store:
        store.set("a", {})
        assert file_names(store) == [name]


@pytest.fixture
def other_codec_store(tmp_path: Path) -> Generator[FileStore, None, None]:
    r"""A store of a codec named ``targz``, on the directory of
    ``gz_store``."""
    codec = CustomCodec()
    codec.name = "targz"
    with FileStore(tmp_path, codec=codec) as store:
        store.set("k", {"x": 1})
        yield store


@pytest.fixture
def gz_store(tmp_path: Path) -> Generator[FileStore, None, None]:
    codec = CustomCodec()
    codec.name = "gz"
    with FileStore(tmp_path, codec=codec) as store:
        yield store


@pytest.mark.usefixtures("other_codec_store")
def test_keys_ignores_the_files_of_a_codec_with_a_name_that_ends_alike(
    gz_store: FileStore,
) -> None:
    assert list(gz_store.keys()) == []


@pytest.mark.usefixtures("other_codec_store")
def test_count_ignores_the_files_of_a_codec_with_a_name_that_ends_alike(
    gz_store: FileStore,
) -> None:
    assert gz_store.count() == 0


def test_clear_keeps_the_files_of_a_codec_with_a_name_that_ends_alike(
    gz_store: FileStore, other_codec_store: FileStore
) -> None:
    gz_store.clear()
    assert other_codec_store.get("k") == {"x": 1}


# --- keys and file names ---


def test_json_file_holds_json(store: FileStore) -> None:
    store.set("1", {"title": "a"})
    assert (store.path / "1.json").read_text(encoding="utf-8") == '{"title": "a"}'


def test_upper_case_key_is_escaped_in_the_file_name(store: FileStore) -> None:
    store.set("User:1", {})
    assert file_names(store) == ["%55ser%3A1.json"]


def test_keys_that_differ_by_case_are_two_files(store: FileStore) -> None:
    store.set("a", {"v": 1})
    store.set("A", {"v": 2})
    assert store.get_many(["a", "A"]) == [{"v": 1}, {"v": 2}]


@pytest.mark.parametrize("key", [".", "..", "../a", "/etc/passwd", "a\\b"])
def test_key_cannot_leave_the_directory(store: FileStore, key: str) -> None:
    store.set(key, {})
    assert [path.name for path in store.path.parent.iterdir()] == ["data"]


@pytest.mark.parametrize(
    "key",
    [
        pytest.param("a" * 250, id="ascii"),
        pytest.param("A" * 83, id="upper"),
        pytest.param("é" * 41, id="accent"),
    ],
)
def test_longest_key(store: FileStore, key: str) -> None:
    store.set(key, {})
    assert list(store.keys()) == [key]


TOO_LONG_KEYS = [
    pytest.param("a" * 251, id="ascii"),
    pytest.param("A" * 84, id="upper"),
    pytest.param("é" * 42, id="accent"),
]


@pytest.mark.parametrize("key", TOO_LONG_KEYS)
@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(lambda s, k: s.get(k), id="get"),
        pytest.param(lambda s, k: s.get_many(["1", k]), id="get_many"),
        pytest.param(lambda s, k: s.contains(k), id="contains"),
        pytest.param(lambda s, k: s.set(k, {}), id="set"),
        pytest.param(lambda s, k: s.set_many({"new": {}, k: {}}), id="set_many"),
        pytest.param(
            lambda s, k: s.set_many({"1": {}, k: {}}, on_conflict="raise"), id="set_many_raise"
        ),
        pytest.param(lambda s, k: s.delete(k), id="delete"),
        pytest.param(lambda s, k: s.delete_many(["1", k]), id="delete_many"),
    ],
)
def test_too_long_key_raises_and_changes_nothing(
    filled_store: FileStore, key: str, operation: Callable[[FileStore, str], Any]
) -> None:
    with pytest.raises(ValueError, match=r"The key is too long for FileStore"):
        operation(filled_store, key)
    assert file_names(filled_store) == ["1.json", "2.json", "3.json"]


def test_lone_surrogate_key_raises_and_writes_nothing(store: FileStore) -> None:
    with pytest.raises(ValueError, match=r"lone surrogate"):
        store.set_many({"a": {}, chr(0xD800): {}})
    assert file_names(store) == []


# --- open / close ---


def test__open_creates_missing_directories(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "nested" / "data")
    store._open()
    assert (tmp_path / "nested" / "data").is_dir()


def test__open_path_that_became_a_file(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "data")
    (tmp_path / "data").write_text("a")
    with pytest.raises(FileExistsError, match=r"data"):
        store.open()
    assert store.closed


def test_close_keeps_the_files(filled_store: FileStore) -> None:
    filled_store.close()
    assert file_names(filled_store) == ["1.json", "2.json", "3.json"]


def test_reopen_keeps_values(filled_store: FileStore) -> None:
    filled_store.close()
    filled_store.open()
    assert filled_store.count() == 3


# --- primitives ---


def test__get_many(filled_store: FileStore) -> None:
    assert filled_store._get_many(["3", "missing", "1", "3"]) == {
        "3": PAYLOADS["3"],
        "1": PAYLOADS["1"],
    }


def test__get_many_directory_is_a_missing_key(store: FileStore) -> None:
    (store.path / "a.json").mkdir()
    assert store._get_many(["a"]) == {}


def test__get_many_unreadable_file(
    filled_store: FileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(*_args: Any) -> None:
        msg = "not allowed"
        raise PermissionError(msg)

    monkeypatch.setattr("builtins.open", deny)
    with pytest.raises(PermissionError, match=r"not allowed"):
        filled_store._get_many(["1"])


@pytest.mark.parametrize("payload", ['{"é": 1}', '{"é": 1}'.encode()])
def test__put_many(store: FileStore, payload: str | bytes) -> None:
    store._put_many({"a": payload})
    assert (store.path / "a.json").read_bytes() == '{"é": 1}'.encode()


def test__put_many_replaces(filled_store: FileStore) -> None:
    filled_store._put_many({"1": "{}"})
    assert filled_store._get_many(["1"]) == {"1": b"{}"}


def test__update(filled_store: FileStore) -> None:
    filled_store._update(["1", "4"], lambda existing: {"4": existing["1"]})
    assert filled_store._get_many(["1", "4"]) == {"1": PAYLOADS["1"], "4": PAYLOADS["1"]}


def test__update_gives_the_existing_payloads_to_the_plan(filled_store: FileStore) -> None:
    received: list[dict] = []
    filled_store._update(["4", "1"], lambda existing: received.append(existing) or {})
    assert received == [{"1": PAYLOADS["1"]}]


def test__update_plan_raises_writes_nothing(filled_store: FileStore) -> None:
    plan = build_plan({"4": "{}", "1": "{}"}, "raise", JsonCodec())
    with pytest.raises(KeyError, match=r"already exist"):
        filled_store._update(["4", "1"], plan)
    assert file_names(filled_store) == ["1.json", "2.json", "3.json"]


def test__delete_many(filled_store: FileStore) -> None:
    filled_store._delete_many(["1", "missing", "1", "3"])
    assert file_names(filled_store) == ["2.json"]


def test__clear(filled_store: FileStore) -> None:
    filled_store._clear()
    assert file_names(filled_store) == []


def test__clear_keeps_the_other_files(filled_store: FileStore) -> None:
    for name in ["User.json", "notes.txt", ".abc.tmp", "1.pkl"]:
        (filled_store.path / name).write_text("{}")
    (filled_store.path / "dir.json").mkdir()
    filled_store._clear()
    assert file_names(filled_store) == [".abc.tmp", "1.pkl", "User.json", "dir.json", "notes.txt"]


def test__count(filled_store: FileStore) -> None:
    assert filled_store._count() == 3


def test__count_ignores_the_other_files(store: FileStore) -> None:
    for name in ["User.json", "a b.json", "%c3%a9.json", "notes.txt", ".abc.tmp", "1.pkl"]:
        (store.path / name).write_text("{}")
    (store.path / "dir.json").mkdir()
    assert store._count() == 0


def test__contains_many(filled_store: FileStore) -> None:
    assert filled_store._contains_many(["1", "missing", "1", "3"]) == {"1", "3"}


@pytest.mark.parametrize(("batch_size", "sizes"), [(1, [1, 1, 1]), (2, [2, 1]), (3, [3])])
def test__iter_batches_sizes(filled_store: FileStore, batch_size: int, sizes: list[int]) -> None:
    assert [len(batch) for batch in filled_store._iter_batches(batch_size)] == sizes


def test__iter_batches_payloads(filled_store: FileStore) -> None:
    assert list(filled_store._iter_batches(10)) == [PAYLOADS]


def test__iter_batches_empty_store(store: FileStore) -> None:
    assert list(store._iter_batches(2)) == []


def test__iter_batches_skips_keys_deleted_since_the_snapshot(filled_store: FileStore) -> None:
    iterator = filled_store._iter_batches(1)
    first = next(iterator)
    filled_store._delete_many(["1", "2", "3"])
    assert (len(first), list(iterator)) == (1, [])


def test__iter_batches_does_not_yield_keys_written_after_the_snapshot(
    filled_store: FileStore,
) -> None:
    iterator = filled_store._iter_batches(1)
    visited = list(next(iterator))
    filled_store._put_many({"4": "{}"})
    visited.extend(key for batch in iterator for key in batch)
    assert sorted(visited) == ["1", "2", "3"]


@pytest.mark.parametrize(("batch_size", "sizes"), [(1, [1, 1, 1]), (2, [2, 1]), (3, [3])])
def test__iter_key_batches_sizes(
    filled_store: FileStore, batch_size: int, sizes: list[int]
) -> None:
    assert [len(batch) for batch in filled_store._iter_key_batches(batch_size)] == sizes


def test__iter_key_batches_does_not_read_the_files(
    filled_store: FileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filled_store, "_get_many", None)
    assert sorted(next(filled_store._iter_key_batches(10))) == ["1", "2", "3"]


def test__iter_key_batches_skips_keys_deleted_since_the_snapshot(
    filled_store: FileStore,
) -> None:
    iterator = filled_store._iter_key_batches(1)
    first = next(iterator)
    filled_store._delete_many(["1", "2", "3"])
    assert (len(first), list(iterator)) == (1, [])


# --- a file name occupied by another file ---


def test_read_only_open_missing_directory_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"No FileStore directory"):
        FileStore(tmp_path / "missing", read_only=True).open()
    assert not (tmp_path / "missing").exists()


def test_read_only_reads(tmp_path: Path) -> None:
    with FileStore(tmp_path) as store:
        store.set("a", {"v": 1})
    with FileStore(tmp_path, read_only=True) as store:
        assert store.get("a") == {"v": 1}


def test_repr_read_only(tmp_path: Path) -> None:
    assert "read_only" in repr(FileStore(tmp_path, read_only=True))


# --- repr ---


def test_repr(filled_store: FileStore) -> None:
    assert repr(filled_store) == (
        f"FileStore(\n  (path): {filled_store.path}\n  (closed): False\n)"
    )


def test_repr_does_not_list_the_directory(
    filled_store: FileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filled_store, "_list_keys", MagicMock(side_effect=AssertionError("scan")))
    assert "FileStore(" in repr(filled_store)


def test__display_fields_closed(tmp_path: Path) -> None:
    assert FileStore(tmp_path)._display_fields() == {
        "path": str(tmp_path.resolve()),
        "closed": True,
    }


def test__display_fields_pickle_codec(tmp_path: Path) -> None:
    codec = PickleCodec()
    assert FileStore(tmp_path, codec=codec)._display_fields()["codec"] is codec


# --- helpers of the instance ---


def test__file_names(store: FileStore) -> None:
    assert store._file_names(["b", "A", "b"]) == {"b": "b.json", "A": "%41.json"}


def test__list_keys(filled_store: FileStore) -> None:
    filled_store.set("A/b", {})
    assert sorted(filled_store._list_keys()) == ["1", "2", "3", "A/b"]


#######################################
#     Tests for _encode_file_name     #
#######################################


@pytest.mark.parametrize(
    ("key", "name"),
    [
        ("", ".json"),
        ("abc-1_.~", "abc-1_.~.json"),
        ("User:1", "%55ser%3A1.json"),
        ("AZ", "%41%5A.json"),
        ("a b/c", "a%20b%2Fc.json"),
        ("%41", "%2541.json"),
        ("é", "%C3%A9.json"),
        ("É", "%C3%89.json"),
        ("..", "...json"),
    ],
)
def test__encode_file_name(key: str, name: str) -> None:
    assert _encode_file_name(key, ".json") == name


def test__encode_file_name_names_differ_when_case_is_ignored() -> None:
    keys = ["a", "A", "%41", "%61", "aA", "Aa", ":", "%3a", "%3A", "é", "É", "%c3%a9"]
    names = {_encode_file_name(key, ".json").lower() for key in keys}
    assert len(names) == len(keys)


def test__encode_file_name_longest() -> None:
    assert len(_encode_file_name("a" * 250, ".json")) == 255


def test__encode_file_name_too_long() -> None:
    with pytest.raises(ValueError, match=r"would have 256 characters, more than 255"):
        _encode_file_name("a" * 251, ".json")


def test__encode_file_name_lone_surrogate() -> None:
    with pytest.raises(ValueError, match=r"lone surrogate"):
        _encode_file_name(chr(0xD800), ".json")


###################################
#     Tests for _escape_upper     #
###################################


@pytest.mark.parametrize(("text", "expected"), [("U", "%55"), ("%3A", "%3A")])
def test__escape_upper(text: str, expected: str) -> None:
    assert _escape_upper(_ESCAPE_OR_UPPER.match(text)) == expected


#######################################
#     Tests for _decode_file_name     #
#######################################


@pytest.mark.parametrize("key", ["", "a", "User:1", "a b/c", "é", "%41", ".."])
def test__decode_file_name(key: str) -> None:
    assert _decode_file_name(_encode_file_name(key, ".json"), ".json") == key


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("a.pkl", id="other_extension"),
        pytest.param("User.json", id="upper_case"),
        pytest.param("%c3%a9.json", id="lower_case_escape"),
        pytest.param("a b.json", id="not_escaped"),
        pytest.param("%61.json", id="needless_escape"),
        pytest.param("%FF.json", id="not_utf8"),
        pytest.param("a" * 251 + ".json", id="too_long"),
    ],
)
def test__decode_file_name_not_a_key(name: str) -> None:
    assert _decode_file_name(name, ".json") is None


#################################
#     Tests for _write_file     #
#################################


@pytest.mark.parametrize("payload", ["é", "é".encode()])
def test__write_file(tmp_path: Path, payload: str | bytes) -> None:
    _write_file(tmp_path / "a", payload)
    assert (tmp_path / "a").read_bytes() == "é".encode()


def test__write_file_leaves_no_temporary_file(tmp_path: Path) -> None:
    _write_file(tmp_path / "a", b"1")
    assert list_directory(tmp_path) == ["a"]


def test__write_file_uses_the_default_permissions(tmp_path: Path) -> None:
    (tmp_path / "reference").write_bytes(b"")
    _write_file(tmp_path / "a", b"1")
    assert (tmp_path / "a").stat().st_mode == (tmp_path / "reference").stat().st_mode


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test__write_file_failure_keeps_the_old_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
) -> None:
    (tmp_path / "a").write_bytes(b"old")

    def fail(*_args: Any) -> None:
        msg = "cannot rename"
        raise error(msg)

    monkeypatch.setattr("os.replace", fail)
    with pytest.raises(error, match=r"cannot rename"):
        _write_file(tmp_path / "a", b"new")
    assert ((tmp_path / "a").read_bytes(), list_directory(tmp_path)) == (b"old", ["a"])


#####################################
#     Tests for _file_extension     #
#####################################


@pytest.mark.parametrize(
    ("name", "extension"),
    [
        ("json", ".json"),
        ("pickle", ".pkl"),
        ("json+gzip", ".json+gzip"),
        ("targz", ".targz"),
        ("pkl2", ".pkl2"),
    ],
)
def test__file_extension(name: str, extension: str) -> None:
    assert _file_extension(name) == extension


@pytest.mark.parametrize("name", ["a.b", "tar.gz", "a.pkl", "x.lock", "lock", "pkl", "tmp"])
def test__file_extension_refused_name(name: str) -> None:
    with pytest.raises(ValueError, match=r"a name cannot contain a dot, or be one of"):
        _file_extension(name)


# --- lock ---


def test__lock_directory_excludes_other_holders(tmp_path: Path) -> None:
    with (
        _lock_directory(tmp_path),
        (tmp_path / ".persista.lock").open("rb") as file,
        pytest.raises(BlockingIOError, match=r"Resource temporarily unavailable"),
    ):
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test__lock_directory_releases_the_lock_after_an_error(tmp_path: Path) -> None:
    msg = "boom"
    with pytest.raises(KeyError, match=r"boom"), _lock_directory(tmp_path):
        raise KeyError(msg)
    with (tmp_path / ".persista.lock").open("rb") as file:
        assert fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB) is None


def test__lock_directory_read_only_lock_file(tmp_path: Path) -> None:
    (tmp_path / ".persista.lock").touch(mode=0o444)
    with _lock_directory(tmp_path):
        assert (tmp_path / ".persista.lock").is_file()


def test__lock_directory_missing_directory(tmp_path: Path) -> None:
    with (
        pytest.raises(FileNotFoundError, match=r"persista\.lock"),
        _lock_directory(tmp_path / "missing"),
    ):
        pass


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda s: s.set("a", {}), id="set"),
        pytest.param(lambda s: s.set("a", {}, on_conflict="merge"), id="merge"),
        pytest.param(lambda s: s.delete("a"), id="delete"),
        pytest.param(lambda s: s.clear(), id="clear"),
    ],
)
def test_writes_create_the_lock_file(store: FileStore, write: Callable[[FileStore], None]) -> None:
    write(store)
    assert (store.path / ".persista.lock").is_file()


def test_reads_do_not_create_the_lock_file(store: FileStore) -> None:
    store.get("a")
    list(store.keys())
    assert not (store.path / ".persista.lock").exists()


def test_the_lock_file_is_not_a_key(store: FileStore) -> None:
    store.set("a", {})
    assert list(store.keys()) == ["a"]


def test__write_files(store: FileStore) -> None:
    store._write_files({"a": "a.json"}, {"a": b"{}"})
    assert file_names(store) == ["a.json"]
