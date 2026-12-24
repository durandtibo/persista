r"""Consistency tests across every ``BaseStore`` implementation.

Each concrete store (:class:`~persista.store.InMemoryStore`,
:class:`~persista.store.SQLiteStore`, :class:`~persista.store.DuckDBStore`,
:class:`~persista.store.RedisStore`,
:class:`~persista.store.LmdbStore`, :class:`~persista.store.FileStore`,
:class:`~persista.store.PostgresStore`) is expected to implement the
exact same behavior for the :class:`~persista.store.BaseStore` contract.
The tests below are parametrized over every available backend (stores
whose optional dependency is missing, or whose server is unreachable, are
skipped rather than omitted) so that a single test body runs -- and must
pass -- identically for every implementation.

The contract of the stores that implement the primitives of
``BaseStore`` is tested in more detail in ``test_contract.py``.
"""

from __future__ import annotations

import copy
import pickle
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Generator, Iterator
from functools import partial
from typing import TYPE_CHECKING, Any

import pytest

from persista.record import Record, filter_by_metadata
from persista.record.analysis import diff_records
from persista.record.store import RecordStore
from persista.store import (
    BaseStore,
    DecodeError,
    DuckDBStore,
    FileStore,
    InMemoryStore,
    LmdbStore,
    PickleCodec,
    PostgresStore,
    RedisStore,
    SQLiteStore,
)
from persista.store.file import _encode_file_name
from persista.testing.fixtures import duckdb_available, lmdb_available
from tests.integration.store.codec_helpers import GzipJsonCodec, TextJsonCodec
from tests.integration.store.postgres_helpers import drop_tables, get_postgres_conninfo
from tests.integration.store.redis_helpers import REDIS_URL, redis_server_reachable

if TYPE_CHECKING:
    from pathlib import Path

    from persista.store import Codec


# The prefix of the PostgreSQL tables of this run of the tests.
POSTGRES_PREFIX = f"consistency_{uuid.uuid4().hex[:12]}_"


@pytest.fixture(scope="module", autouse=True)
def _postgres_cleanup() -> Generator[None, None, None]:
    r"""Remove the tables of the PostgreSQL stores once the tests have
    run."""
    yield
    drop_tables(POSTGRES_PREFIX)


def redis_store(codec: Codec | None = None) -> RedisStore:
    r"""Return a Redis store with a new namespace, so that it shares no
    data with another store of the server."""
    return RedisStore(REDIS_URL, codec=codec, namespace=f"persista-test-{uuid.uuid4().hex}")


def _store_factories() -> list[pytest.mark.ParameterSet]:
    r"""Return one ``pytest.param`` per store backend.

    Each param wraps a zero-argument factory that creates a fresh, empty
    store instance. Stores whose optional dependency is not installed
    (DuckDB, Redis, LMDB, Postgres), or whose server is unreachable
    (Redis) or whose container could not be started (Postgres), are
    marked as skipped rather than omitted, so they are still visible (as
    skips) in `pytest -k`/reports.
    """
    redis_skip = pytest.mark.skipif(
        not redis_server_reachable(), reason="Requires a reachable Redis server"
    )
    postgres_conninfo = get_postgres_conninfo()
    postgres_skip = pytest.mark.skipif(
        postgres_conninfo is None, reason="Requires Docker and psycopg"
    )
    return [
        pytest.param(InMemoryStore, id="in_memory"),
        pytest.param(lambda: SQLiteStore(":memory:"), id="sqlite"),
        pytest.param(
            lambda: DuckDBStore(":memory:"),
            id="duckdb",
            marks=duckdb_available,
        ),
        pytest.param(redis_store, id="redis", marks=redis_skip),
        pytest.param(lambda: redis_store(PickleCodec()), id="pickle_redis", marks=redis_skip),
        pytest.param(lambda: LmdbStore(tempfile.mkdtemp()), id="lmdb", marks=lmdb_available),
        pytest.param(
            lambda: LmdbStore(tempfile.mkdtemp(), codec=PickleCodec()),
            id="pickle_lmdb",
            marks=lmdb_available,
        ),
        pytest.param(lambda: FileStore(tempfile.mkdtemp()), id="file"),
        pytest.param(lambda: FileStore(tempfile.mkdtemp(), codec=PickleCodec()), id="pickle_file"),
        pytest.param(
            lambda: PostgresStore(postgres_conninfo, table=f"{POSTGRES_PREFIX}{uuid.uuid4().hex}"),
            id="postgres",
            marks=postgres_skip,
        ),
        pytest.param(
            lambda: PostgresStore(
                postgres_conninfo,
                codec=PickleCodec(),
                table=f"{POSTGRES_PREFIX}{uuid.uuid4().hex}",
            ),
            id="pickle_postgres",
            marks=postgres_skip,
        ),
        *_custom_codec_factories(redis_skip, postgres_conninfo, postgres_skip),
    ]


def _custom_codec_factories(
    redis_skip: pytest.MarkDecorator,
    postgres_conninfo: str | None,
    postgres_skip: pytest.MarkDecorator,
) -> list[pytest.mark.ParameterSet]:
    r"""Return the stores that keep their values with a codec that is
    not built in, one binary and one text."""
    params = []
    for codec, prefix in [(GzipJsonCodec(), "gzip"), (TextJsonCodec(), "text")]:
        params += [
            pytest.param(partial(InMemoryStore, codec=codec), id=f"{prefix}_in_memory"),
            pytest.param(partial(SQLiteStore, ":memory:", codec=codec), id=f"{prefix}_sqlite"),
            pytest.param(
                partial(DuckDBStore, ":memory:", codec=codec),
                id=f"{prefix}_duckdb",
                marks=duckdb_available,
            ),
            pytest.param(partial(redis_store, codec), id=f"{prefix}_redis", marks=redis_skip),
            pytest.param(
                lambda codec=codec: LmdbStore(tempfile.mkdtemp(), codec=codec),
                id=f"{prefix}_lmdb",
                marks=lmdb_available,
            ),
            pytest.param(
                lambda codec=codec: FileStore(tempfile.mkdtemp(), codec=codec),
                id=f"{prefix}_file",
            ),
            pytest.param(
                lambda codec=codec: PostgresStore(
                    postgres_conninfo, codec=codec, table=f"{POSTGRES_PREFIX}{uuid.uuid4().hex}"
                ),
                id=f"{prefix}_postgres",
                marks=postgres_skip,
            ),
        ]
    return params


@pytest.fixture(params=_store_factories())
def store(request: pytest.FixtureRequest) -> Generator[BaseStore, None, None]:
    with request.param() as store:
        yield store
        # Remove the data of the namespace from the shared server. Some
        # tests close the store themselves.
        if isinstance(store, RedisStore):
            store.open()
            store.clear()


@pytest.fixture(params=_store_factories())
def unopened_store(request: pytest.FixtureRequest) -> Generator[BaseStore, None, None]:
    store = request.param()
    yield store
    if not store.closed:
        store.close()


@pytest.fixture(scope="module")
def items() -> dict[str, dict[str, Any]]:
    return {
        "1": {
            "title": "Intro to Python",
            "author": "Alice",
            "year": 2022,
            "category": "Programming",
        },
        "2": {
            "title": "Advanced Python",
            "author": "Alice",
            "year": 2023,
            "category": "Programming",
        },
        "3": {"title": "History of Rome", "author": "Bob", "year": 2021, "category": "History"},
        "4": {"title": "History of Greece", "author": "Bob", "year": 2020, "category": "History"},
    }


###############################################
#     Consistency tests for BaseStore API      #
###############################################


# --- get / set ---


def test_get_missing_key_returns_none(store: BaseStore) -> None:
    assert store.get("nonexistent") is None


def test_set_then_get_round_trips(store: BaseStore) -> None:
    store.set("1", {"text": "hello", "n": 1})
    assert store.get("1") == {"text": "hello", "n": 1}


def test_set_default_overwrites_existing(store: BaseStore) -> None:
    store.set("1", {"text": "original"})
    store.set("1", {"text": "updated"})
    assert store.get("1") == {"text": "updated"}
    assert store.count() == 1


def test_set_on_conflict_raise(store: BaseStore) -> None:
    store.set("1", {"text": "original"})
    with pytest.raises(KeyError, match=r"1"):
        store.set("1", {"text": "updated"}, on_conflict="raise")
    assert store.get("1") == {"text": "original"}


def test_set_on_conflict_skip(store: BaseStore) -> None:
    store.set("1", {"text": "original"})
    store.set("1", {"text": "updated"}, on_conflict="skip")
    assert store.get("1") == {"text": "original"}


def test_set_on_conflict_overwrite(store: BaseStore) -> None:
    store.set("1", {"text": "original"})
    store.set("1", {"text": "updated"}, on_conflict="overwrite")
    assert store.get("1") == {"text": "updated"}


def test_set_on_conflict_merge(store: BaseStore) -> None:
    store.set("1", {"text": "original", "author": "Alice"})
    store.set("1", {"text": "updated"}, on_conflict="merge")
    assert store.get("1") == {"text": "updated", "author": "Alice"}


def test_set_on_conflict_invalid_raises(store: BaseStore) -> None:
    with pytest.raises(ValueError, match=r"on_conflict must be one of"):
        store.set("1", {"text": "hello"}, on_conflict="bogus")


def test_set_on_conflict_is_keyword_only(store: BaseStore) -> None:
    with pytest.raises(TypeError, match=r"positional argument"):
        store.set("1", {"text": "hello"}, "skip")


def test_set_many_on_conflict_is_keyword_only(store: BaseStore) -> None:
    with pytest.raises(TypeError, match=r"positional argument"):
        store.set_many({"1": {"text": "hello"}}, "skip")


def test_set_batches_on_conflict_is_keyword_only(store: BaseStore) -> None:
    with pytest.raises(TypeError, match=r"positional argument"):
        store.set_batches([("1", {"text": "hello"})], "skip")


async def test_aset_on_conflict_is_keyword_only(store: BaseStore) -> None:
    with pytest.raises(TypeError, match=r"positional argument"):
        await store.aset("1", {"text": "hello"}, "skip")


async def test_aset_many_on_conflict_is_keyword_only(store: BaseStore) -> None:
    with pytest.raises(TypeError, match=r"positional argument"):
        await store.aset_many({"1": {"text": "hello"}}, "skip")


async def test_aset_batches_on_conflict_is_keyword_only(store: BaseStore) -> None:
    with pytest.raises(TypeError, match=r"positional argument"):
        await store.aset_batches([("1", {"text": "hello"})], "skip")


def test_set_batches_empty_closed_store_raises(unopened_store: BaseStore) -> None:
    with pytest.raises(RuntimeError, match=r"not open"):
        unopened_store.set_batches([])


async def test_aset_batches_empty_closed_store_raises(unopened_store: BaseStore) -> None:
    with pytest.raises(RuntimeError, match=r"not open"):
        await unopened_store.aset_batches([])


def test_set_batches_empty_invalid_on_conflict_raises(store: BaseStore) -> None:
    with pytest.raises(ValueError, match=r"on_conflict must be one of"):
        store.set_batches([], on_conflict="bogus")


async def test_aset_batches_empty_invalid_on_conflict_raises(store: BaseStore) -> None:
    with pytest.raises(ValueError, match=r"on_conflict must be one of"):
        await store.aset_batches([], on_conflict="bogus")


# --- get_many ---


def test_get_many_preserves_order(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    assert store.get_many(["3", "1", "2"]) == [items["3"], items["1"], items["2"]]


def test_get_many_returns_none_for_missing(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    store.set_many(items)
    result = store.get_many(["1", "99", "2"])
    assert result[1] is None


def test_get_many_empty_list_returns_empty_list(store: BaseStore) -> None:
    assert store.get_many([]) == []


# --- set_many ---


def test_set_many_increases_count(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    assert store.count() == len(items)


def test_set_many_empty_is_no_op(store: BaseStore) -> None:
    store.set_many({})
    assert store.count() == 0


def test_set_many_on_conflict_raise(store: BaseStore) -> None:
    store.set_many({"1": {"text": "original"}, "2": {"text": "other"}})
    with pytest.raises(KeyError, match=r"1"):
        store.set_many({"1": {"text": "updated"}, "3": {"text": "new"}}, on_conflict="raise")
    assert store.get("1") == {"text": "original"}
    assert store.get("3") is None


def test_set_many_on_conflict_skip(store: BaseStore) -> None:
    store.set_many({"1": {"text": "original"}})
    store.set_many({"1": {"text": "updated"}, "2": {"text": "new"}}, on_conflict="skip")
    assert store.get("1") == {"text": "original"}
    assert store.get("2") == {"text": "new"}


def test_set_many_on_conflict_merge(store: BaseStore) -> None:
    store.set_many({"1": {"text": "original", "author": "Alice"}})
    store.set_many({"1": {"text": "updated"}}, on_conflict="merge")
    assert store.get("1") == {"text": "updated", "author": "Alice"}


# --- set_batches ---


def test_set_batches_writes_all_pairs(store: BaseStore) -> None:
    store.set_batches([("1", {"v": 1}), ("2", {"v": 2}), ("3", {"v": 3})], batch_size=2)
    assert store.count() == 3
    assert store.get("2") == {"v": 2}


def test_set_batches_empty_is_no_op(store: BaseStore) -> None:
    store.set_batches([])
    assert store.count() == 0


# --- filter ---


def test_filter_no_args_returns_all(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    assert len(store.filter()) == len(items)


def test_filter_single_field(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    result = store.filter(author="Alice")
    assert all(r["author"] == "Alice" for r in result.values())
    assert len(result) == 2


def test_filter_multiple_fields(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    assert len(store.filter(author="Alice", category="Programming")) == 2


def test_filter_no_match_returns_empty(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    assert store.filter(author="Charlie") == {}


def test_filter_integer_field_value(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    result = store.filter(year=2022)
    assert len(result) == 1
    assert next(iter(result.values()))["title"] == "Intro to Python"


def test_filter_empty_store_returns_empty(store: BaseStore) -> None:
    assert store.filter(author="Alice") == {}


# --- delete / delete_many ---


def test_delete_removes_value(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    store.delete("1")
    assert store.count() == len(items) - 1
    assert store.get("1") is None


def test_delete_nonexistent_is_silent(store: BaseStore) -> None:
    store.delete("nonexistent")


def test_delete_many_removes_values(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    store.delete_many(["1", "3"])
    assert store.count() == len(items) - 2
    assert store.get("1") is None
    assert store.get("3") is None


def test_delete_many_empty_list_is_no_op(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    store.set_many(items)
    store.delete_many([])
    assert store.count() == len(items)


def test_delete_many_nonexistent_keys_are_silent(store: BaseStore) -> None:
    store.delete_many(["99", "100"])


# --- clear ---


def test_clear_removes_all_values(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    store.clear()
    assert store.count() == 0
    assert list(store.keys()) == []


def test_clear_empty_store_is_no_op(store: BaseStore) -> None:
    store.clear()
    assert store.count() == 0


def test_clear_returns_none(store: BaseStore) -> None:
    assert store.clear() is None


def test_clear_then_set_works(store: BaseStore) -> None:
    store.set("1", {"text": "hello"})
    store.clear()
    store.set("2", {"text": "world"})
    assert store.count() == 1
    assert store.get("2") == {"text": "world"}


# --- contains_many ---


def test_contains_many_mixed(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    assert store.contains_many(["1", "99", "3", "42"]) == [True, False, True, False]


def test_contains_many_empty_input_returns_empty_lists(store: BaseStore) -> None:
    assert store.contains_many([]) == []


def test_contains_many_empty_store_returns_all_missing(store: BaseStore) -> None:
    assert store.contains_many(["1", "2"]) == [False, False]


# --- keys / values ---


def test_keys_empty_store_yields_nothing(store: BaseStore) -> None:
    assert list(store.keys()) == []


def test_keys_returns_all_keys(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    assert sorted(store.keys()) == sorted(items.keys())


def test_values_returns_all_values(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    result = list(store.values())
    assert len(result) == len(items)
    assert {v["title"] for v in result} == {v["title"] for v in items.values()}


# --- iter_batches ---


def test_iter_batches_empty_store_yields_nothing(store: BaseStore) -> None:
    assert list(store.iter_batches()) == []


def test_iter_batches_returns_generator(store: BaseStore) -> None:
    assert isinstance(store.iter_batches(), Iterator)


def test_iter_batches_returns_all_key_value_pairs(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    store.set_many(items)
    result: dict[str, dict[str, Any]] = {}
    for batch in store.iter_batches(batch_size=2):
        result.update(batch)
    assert result == items


def test_iter_batches_yields_correct_batch_sizes(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    store.set_many(items)
    batches = list(store.iter_batches(batch_size=2))
    assert sorted(len(b) for b in batches) == [2, 2]


def test_iter_batches_zero_batch_size_raises(store: BaseStore) -> None:
    with pytest.raises(ValueError, match=r"batch_size must be greater than 0"):
        list(store.iter_batches(batch_size=0))


# --- count ---


def test_count_empty_store(store: BaseStore) -> None:
    assert store.count() == 0


def test_count_after_set_many(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    store.set_many(items)
    assert store.count() == len(items)


# --- close / context manager ---


def test_close_is_idempotent(store: BaseStore) -> None:
    store.close()
    store.close()  # should not raise


def test_close_returns_none(store: BaseStore) -> None:
    assert store.close() is None


def test_open_is_idempotent(store: BaseStore) -> None:
    store.open()  # already open via fixture; should not raise or reconnect
    store.set("1", {"text": "hello"})
    assert store.get("1") == {"text": "hello"}


async def test_aopen_is_idempotent(store: BaseStore) -> None:
    await store.aopen()  # already open via fixture; should not raise or reconnect
    await store.aset("1", {"text": "hello"})
    assert await store.aget("1") == {"text": "hello"}


def test_get_before_open_raises(unopened_store: BaseStore) -> None:
    with pytest.raises(RuntimeError, match="not open"):
        unopened_store.get("1")


def test_repr_works_when_open(store: BaseStore) -> None:
    assert repr(store).startswith(f"{type(store).__name__}(")


def test_str_works_when_open(store: BaseStore) -> None:
    assert str(store).startswith(f"{type(store).__name__}(")


def test_repr_works_when_closed(unopened_store: BaseStore) -> None:
    assert repr(unopened_store).startswith(f"{type(unopened_store).__name__}(")


def test_str_works_when_closed(unopened_store: BaseStore) -> None:
    assert str(unopened_store).startswith(f"{type(unopened_store).__name__}(")


def test_repr_works_after_close(store: BaseStore) -> None:
    store.close()
    assert repr(store).startswith(f"{type(store).__name__}(")


def test_str_works_after_close(store: BaseStore) -> None:
    store.close()
    assert str(store).startswith(f"{type(store).__name__}(")


def test_context_manager_usable_for_reads_and_writes(store: BaseStore) -> None:
    store.set_many(
        {
            "1": {"text": "hello", "author": "Alice"},
            "2": {"text": "world", "author": "Bob"},
        }
    )
    assert store.count() == 2
    assert store.filter(author="Alice")["1"]["text"] == "hello"
    store.delete("1")
    assert store.count() == 1


####################################################
#     Cross-store comparisons in a single test      #
####################################################

# The tests above run the exact same body once per backend (parametrized
# fixture), which is the main way this suite catches a backend that
# behaves differently. The test below goes one step further and compares
# every available backend's output *against each other* directly, within
# a single test, for a representative end-to-end workflow.


def _all_available_stores() -> Generator[tuple[str, BaseStore], None, None]:
    for factory_param in _store_factories():
        (factory,) = factory_param.values
        store_id = factory_param.id
        skip_marks = [m for m in factory_param.marks if m.name == "skipif"]
        if any(mark.args[0] for mark in skip_marks):
            continue
        store: BaseStore = factory()
        store.open()
        yield store_id, store


def test_cross_store_outputs_are_identical(items: dict[str, dict[str, Any]]) -> None:
    results: dict[str, Any] = {}
    stores: list[BaseStore] = []
    try:
        for store_id, store in _all_available_stores():
            stores.append(store)
            store.set_many(items)
            store.set("5", {"title": "Cooking Basics", "author": "Alice", "category": "Food"})
            store.delete("5")
            store.set("1", {**items["1"], "year": 2099}, on_conflict="merge")

            results[store_id] = {
                "count": store.count(),
                "get_1": store.get("1"),
                "get_missing": store.get("nonexistent"),
                "get_many": store.get_many(["3", "1", "99"]),
                "filter_alice": sorted(
                    (v["title"] for v in store.filter(author="Alice").values()),
                ),
                "filter_none": store.filter(author="Charlie"),
                "contains_many": store.contains_many(["1", "99", "3"]),
                "keys": sorted(store.keys()),
                "values_titles": sorted(v["title"] for v in store.values()),
            }
    finally:
        for store in stores:
            if isinstance(store, RedisStore):
                store.clear()
            store.close()

    if len(results) < 2:
        pytest.skip("Need at least two available stores to compare")
    reference_id, reference = next(iter(results.items()))
    for store_id, result in results.items():
        assert result == reference, (
            f"Store {store_id!r} produced a different result than {reference_id!r}: "
            f"{result} != {reference}"
        )


#############################################################
#     Consistency tests for the async (`a`-prefixed) API    #
#############################################################

# The tests below mirror the sync tests above, but exercise each store's
# async methods (`aget`, `aset`, ...) using the exact same parametrized
# `store` fixture -- there is no separate async store class, since
# `BaseStore` supports both sync and async usage on the same instance.


# --- aget / aset ---


async def test_aget_missing_key_returns_none(store: BaseStore) -> None:
    assert await store.aget("nonexistent") is None


async def test_aset_then_aget_round_trips(store: BaseStore) -> None:
    await store.aset("1", {"text": "hello", "n": 1})
    assert await store.aget("1") == {"text": "hello", "n": 1}


async def test_aset_default_overwrites_existing(store: BaseStore) -> None:
    await store.aset("1", {"text": "original"})
    await store.aset("1", {"text": "updated"})
    assert await store.aget("1") == {"text": "updated"}
    assert await store.acount() == 1


async def test_aset_on_conflict_raise(store: BaseStore) -> None:
    await store.aset("1", {"text": "original"})
    with pytest.raises(KeyError, match=r"1"):
        await store.aset("1", {"text": "updated"}, on_conflict="raise")
    assert await store.aget("1") == {"text": "original"}


async def test_aset_on_conflict_skip(store: BaseStore) -> None:
    await store.aset("1", {"text": "original"})
    await store.aset("1", {"text": "updated"}, on_conflict="skip")
    assert await store.aget("1") == {"text": "original"}


async def test_aset_on_conflict_overwrite(store: BaseStore) -> None:
    await store.aset("1", {"text": "original"})
    await store.aset("1", {"text": "updated"}, on_conflict="overwrite")
    assert await store.aget("1") == {"text": "updated"}


async def test_aset_on_conflict_merge(store: BaseStore) -> None:
    await store.aset("1", {"text": "original", "author": "Alice"})
    await store.aset("1", {"text": "updated"}, on_conflict="merge")
    assert await store.aget("1") == {"text": "updated", "author": "Alice"}


async def test_aset_on_conflict_invalid_raises(store: BaseStore) -> None:
    with pytest.raises(ValueError, match=r"on_conflict must be one of"):
        await store.aset("1", {"text": "hello"}, on_conflict="bogus")


# --- aget_many ---


async def test_aget_many_preserves_order(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    assert await store.aget_many(["3", "1", "2"]) == [items["3"], items["1"], items["2"]]


async def test_aget_many_returns_none_for_missing(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    result = await store.aget_many(["1", "99", "2"])
    assert result[1] is None


async def test_aget_many_empty_list_returns_empty_list(store: BaseStore) -> None:
    assert await store.aget_many([]) == []


# --- aset_many ---


async def test_aset_many_increases_count(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    assert await store.acount() == len(items)


async def test_aset_many_empty_is_no_op(store: BaseStore) -> None:
    await store.aset_many({})
    assert await store.acount() == 0


async def test_aset_many_on_conflict_raise(store: BaseStore) -> None:
    await store.aset_many({"1": {"text": "original"}, "2": {"text": "other"}})
    with pytest.raises(KeyError, match=r"1"):
        await store.aset_many({"1": {"text": "updated"}, "3": {"text": "new"}}, on_conflict="raise")
    assert await store.aget("1") == {"text": "original"}
    assert await store.aget("3") is None


async def test_aset_many_on_conflict_skip(store: BaseStore) -> None:
    await store.aset_many({"1": {"text": "original"}})
    await store.aset_many({"1": {"text": "updated"}, "2": {"text": "new"}}, on_conflict="skip")
    assert await store.aget("1") == {"text": "original"}
    assert await store.aget("2") == {"text": "new"}


async def test_aset_many_on_conflict_merge(store: BaseStore) -> None:
    await store.aset_many({"1": {"text": "original", "author": "Alice"}})
    await store.aset_many({"1": {"text": "updated"}}, on_conflict="merge")
    assert await store.aget("1") == {"text": "updated", "author": "Alice"}


# --- aset_batches ---


async def test_aset_batches_writes_all_pairs(store: BaseStore) -> None:
    await store.aset_batches([("1", {"v": 1}), ("2", {"v": 2}), ("3", {"v": 3})], batch_size=2)
    assert await store.acount() == 3
    assert await store.aget("2") == {"v": 2}


async def test_aset_batches_empty_is_no_op(store: BaseStore) -> None:
    await store.aset_batches([])
    assert await store.acount() == 0


# --- afilter ---


async def test_afilter_no_args_returns_all(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    assert len(await store.afilter()) == len(items)


async def test_afilter_single_field(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    await store.aset_many(items)
    result = await store.afilter(author="Alice")
    assert all(r["author"] == "Alice" for r in result.values())
    assert len(result) == 2


async def test_afilter_multiple_fields(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    await store.aset_many(items)
    assert len(await store.afilter(author="Alice", category="Programming")) == 2


async def test_afilter_no_match_returns_empty(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    assert await store.afilter(author="Charlie") == {}


async def test_afilter_integer_field_value(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    result = await store.afilter(year=2022)
    assert len(result) == 1
    assert next(iter(result.values()))["title"] == "Intro to Python"


async def test_afilter_empty_store_returns_empty(store: BaseStore) -> None:
    assert await store.afilter(author="Alice") == {}


# --- adelete / adelete_many ---


async def test_adelete_removes_value(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    await store.aset_many(items)
    await store.adelete("1")
    assert await store.acount() == len(items) - 1
    assert await store.aget("1") is None


async def test_adelete_nonexistent_is_silent(store: BaseStore) -> None:
    await store.adelete("nonexistent")


async def test_adelete_many_removes_values(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    await store.adelete_many(["1", "3"])
    assert await store.acount() == len(items) - 2
    assert await store.aget("1") is None
    assert await store.aget("3") is None


async def test_adelete_many_empty_list_is_no_op(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    await store.adelete_many([])
    assert await store.acount() == len(items)


async def test_adelete_many_nonexistent_keys_are_silent(store: BaseStore) -> None:
    await store.adelete_many(["99", "100"])


# --- aclear ---


async def test_aclear_removes_all_values(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    await store.aclear()
    assert await store.acount() == 0
    assert [key async for key in store.akeys()] == []


async def test_aclear_empty_store_is_no_op(store: BaseStore) -> None:
    await store.aclear()
    assert await store.acount() == 0


async def test_aclear_returns_none(store: BaseStore) -> None:
    assert await store.aclear() is None


async def test_aclear_then_aset_works(store: BaseStore) -> None:
    await store.aset("1", {"text": "hello"})
    await store.aclear()
    await store.aset("2", {"text": "world"})
    assert await store.acount() == 1
    assert await store.aget("2") == {"text": "world"}


# --- acontains_many ---


async def test_acontains_many_mixed(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    await store.aset_many(items)
    assert await store.acontains_many(["1", "99", "3", "42"]) == [True, False, True, False]


async def test_acontains_many_empty_input_returns_empty_lists(store: BaseStore) -> None:
    assert await store.acontains_many([]) == []


async def test_acontains_many_empty_store_returns_all_missing(store: BaseStore) -> None:
    assert await store.acontains_many(["1", "2"]) == [False, False]


# --- akeys / avalues ---


async def test_akeys_empty_store_yields_nothing(store: BaseStore) -> None:
    assert [key async for key in store.akeys()] == []


async def test_akeys_returns_all_keys(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    await store.aset_many(items)
    result = [key async for key in store.akeys()]
    assert sorted(result) == sorted(items.keys())


async def test_avalues_returns_all_values(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    result = [value async for value in store.avalues()]
    assert len(result) == len(items)
    assert {v["title"] for v in result} == {v["title"] for v in items.values()}


# --- aiter_batches ---


async def test_aiter_batches_empty_store_yields_nothing(store: BaseStore) -> None:
    assert [batch async for batch in store.aiter_batches()] == []


async def test_aiter_batches_returns_async_iterator(store: BaseStore) -> None:
    assert isinstance(store.aiter_batches(), AsyncIterator)


async def test_aiter_batches_returns_all_key_value_pairs(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    result: dict[str, dict[str, Any]] = {}
    async for batch in store.aiter_batches(batch_size=2):
        result.update(batch)
    assert result == items


async def test_aiter_batches_yields_correct_batch_sizes(
    store: BaseStore, items: dict[str, dict[str, Any]]
) -> None:
    await store.aset_many(items)
    batches = [batch async for batch in store.aiter_batches(batch_size=2)]
    assert sorted(len(b) for b in batches) == [2, 2]


async def test_aiter_batches_zero_batch_size_raises(store: BaseStore) -> None:
    with pytest.raises(ValueError, match=r"batch_size must be greater than 0"):
        async for _ in store.aiter_batches(batch_size=0):
            pass


# --- acount ---


async def test_acount_empty_store(store: BaseStore) -> None:
    assert await store.acount() == 0


async def test_acount_after_aset_many(store: BaseStore, items: dict[str, dict[str, Any]]) -> None:
    await store.aset_many(items)
    assert await store.acount() == len(items)


# --- aclose / async context manager ---


async def test_aclose_is_idempotent(store: BaseStore) -> None:
    await store.aclose()
    await store.aclose()  # should not raise


async def test_aclose_returns_none(store: BaseStore) -> None:
    assert await store.aclose() is None


async def test_async_context_manager_usable_for_reads_and_writes(store: BaseStore) -> None:
    await store.aset_many(
        {
            "1": {"text": "hello", "author": "Alice"},
            "2": {"text": "world", "author": "Bob"},
        }
    )
    assert await store.acount() == 2
    result = await store.afilter(author="Alice")
    assert result["1"]["text"] == "hello"
    await store.adelete("1")
    assert await store.acount() == 1


###################################################################
#     Cross-store comparisons in a single test (async API)        #
###################################################################


async def _all_available_stores_async() -> AsyncIterator[tuple[str, BaseStore]]:
    for factory_param in _store_factories():
        (factory,) = factory_param.values
        store_id = factory_param.id
        skip_marks = [m for m in factory_param.marks if m.name == "skipif"]
        if any(mark.args[0] for mark in skip_marks):
            continue
        store: BaseStore = factory()
        await store.aopen()
        yield store_id, store


async def test_cross_store_outputs_are_identical_async(items: dict[str, dict[str, Any]]) -> None:
    results: dict[str, Any] = {}
    stores: list[BaseStore] = []
    try:
        async for store_id, store in _all_available_stores_async():
            stores.append(store)
            await store.aset_many(items)
            await store.aset(
                "5", {"title": "Cooking Basics", "author": "Alice", "category": "Food"}
            )
            await store.adelete("5")
            await store.aset("1", {**items["1"], "year": 2099}, on_conflict="merge")

            results[store_id] = {
                "count": await store.acount(),
                "get_1": await store.aget("1"),
                "get_missing": await store.aget("nonexistent"),
                "get_many": await store.aget_many(["3", "1", "99"]),
                "filter_alice": sorted(
                    (v["title"] for v in (await store.afilter(author="Alice")).values()),
                ),
                "filter_none": await store.afilter(author="Charlie"),
                "contains_many": await store.acontains_many(["1", "99", "3"]),
                "keys": sorted([key async for key in store.akeys()]),
                "values_titles": sorted([v["title"] async for v in store.avalues()]),
            }
    finally:
        for store in stores:
            if isinstance(store, RedisStore):
                await store.aclear()
            await store.aclose()

    if len(results) < 2:
        pytest.skip("Need at least two available stores to compare")
    reference_id, reference = next(iter(results.items()))
    for store_id, result in results.items():
        assert result == reference, (
            f"Store {store_id!r} produced a different result than {reference_id!r}: "
            f"{result} != {reference}"
        )


################################################################
#     Consistency tests for values that a typed store lost     #
################################################################

# The removed typed stores dropped ``None`` fields, changed booleans and
# failed on some field names. The stores that are left keep a value as
# one payload, on every backend.


@pytest.fixture
def awkward_value() -> dict[str, Any]:
    return {
        "missing": None,
        "flag": True,
        "count": 1,
        "text": "1",
        "extra": "a",
        "_key_": "b",
        "_KEY_": "c",
        "key": "d",
        "order": 4,
    }


def test_round_trip_keeps_every_field(store: BaseStore, awkward_value: dict[str, Any]) -> None:
    store.set("1", awkward_value)
    assert store.get("1") == awkward_value


async def test_async_round_trip_keeps_every_field(
    store: BaseStore, awkward_value: dict[str, Any]
) -> None:
    await store.aset("1", awkward_value)
    assert await store.aget("1") == awkward_value


def test_round_trip_keeps_boolean_type(store: BaseStore) -> None:
    store.set("1", {"flag": True})
    assert store.get("1")["flag"] is True


@pytest.mark.parametrize("field", ["extra", "_key_", "_KEY_", "key", "order"])
def test_filter_on_reserved_looking_field_name(
    store: BaseStore, awkward_value: dict[str, Any], field: str
) -> None:
    store.set("1", awkward_value)
    assert store.filter(**{field: awkward_value[field]}) == {"1": awkward_value}


######################################################
#     Consistency tests for RecordStore backends     #
######################################################

# ``RecordStore`` is the only record store, so it must behave the same
# over every store. The ``store`` fixture is already open.


@pytest.fixture
def record_store(store: BaseStore) -> RecordStore:
    return RecordStore(store)


@pytest.fixture
def records(items: dict[str, dict[str, Any]]) -> list[Record]:
    return [Record(id=key, metadata=value) for key, value in items.items()]


@pytest.mark.parametrize("field_filters", [{}, {"author": "Alice"}, {"year": 2021}])
def test_record_store_filter_matches_store_filter(
    record_store: RecordStore, records: list[Record], field_filters: dict[str, Any]
) -> None:
    record_store.set_many(records)
    result = {record.id: dict(record.metadata) for record in record_store.filter(**field_filters)}
    assert result == record_store.store.filter(**field_filters)


@pytest.mark.parametrize("value", [1, 1.0, "1", True, None, [1], [True], {"a": 1}])
def test_record_store_filter_matches_filter_by_metadata(
    record_store: RecordStore, value: object
) -> None:
    values = [1, 1.0, "1", True, None, [1], [True], {"a": 1.0}]
    records = [Record(id=str(i), metadata={"v": v}) for i, v in enumerate(values)]
    records.append(Record(id="absent"))
    record_store.set_many(records)
    expected = [record.id for record in filter_by_metadata(records, "v", value)]
    assert sorted(record.id for record in record_store.filter(v=value)) == expected


def test_record_store_returns_records_that_can_be_copied(record_store: RecordStore) -> None:
    record_store.set(Record(id="1", metadata={"tags": ["a"]}))
    record = record_store.get("1")
    assert copy.deepcopy(record) == Record(id="1", metadata={"tags": ["a"]})


def test_record_store_round_trip_keeps_derived_id(record_store: RecordStore) -> None:
    record = Record.from_metadata({"source": "a.txt", "page": 1, "score": 0.5, "tags": ["a"]})
    record_store.set(record)
    assert Record.from_metadata(record_store.get(record.id).metadata).id == record.id


def test_record_store_filter_returns_record_ids(
    record_store: RecordStore, records: list[Record]
) -> None:
    record_store.set_many(records)
    assert sorted(record.id for record in record_store.filter(author="Bob")) == ["3", "4"]


async def test_record_store_afilter_returns_record_ids(
    record_store: RecordStore, records: list[Record]
) -> None:
    await record_store.aset_many(records)
    result = await record_store.afilter(author="Bob")
    assert sorted(record.id for record in result) == ["3", "4"]


@pytest.mark.parametrize(
    ("on_conflict", "expected"),
    [
        ("overwrite", {"b": 2}),
        ("skip", {"a": 1}),
        ("merge", {"a": 1, "b": 2}),
    ],
)
def test_record_store_set_on_conflict(
    record_store: RecordStore, on_conflict: str, expected: dict[str, int]
) -> None:
    record_store.set(Record(id="1", metadata={"a": 1}))
    record_store.set(Record(id="1", metadata={"b": 2}), on_conflict=on_conflict)
    assert record_store.get("1") == Record(id="1", metadata=expected)


@pytest.mark.parametrize(
    ("on_conflict", "expected"),
    [
        ("overwrite", {"b": 2}),
        ("skip", {"a": 1}),
        ("merge", {"a": 1, "b": 2}),
    ],
)
async def test_record_store_aset_on_conflict(
    record_store: RecordStore, on_conflict: str, expected: dict[str, int]
) -> None:
    await record_store.aset(Record(id="1", metadata={"a": 1}))
    await record_store.aset(Record(id="1", metadata={"b": 2}), on_conflict=on_conflict)
    assert await record_store.aget("1") == Record(id="1", metadata=expected)


def test_record_store_set_many_raise_writes_nothing(record_store: RecordStore) -> None:
    record_store.set(Record(id="1", metadata={"a": 1}))
    with pytest.raises(KeyError, match=r"already exist"):
        record_store.set_many([Record(id="2"), Record(id="1")], on_conflict="raise")
    assert list(record_store.keys()) == ["1"]


async def test_record_store_aset_many_raise_writes_nothing(record_store: RecordStore) -> None:
    await record_store.aset(Record(id="1", metadata={"a": 1}))
    with pytest.raises(KeyError, match=r"already exist"):
        await record_store.aset_many([Record(id="2"), Record(id="1")], on_conflict="raise")
    assert [key async for key in record_store.akeys()] == ["1"]


def test_record_store_set_batches(record_store: RecordStore, records: list[Record]) -> None:
    record_store.set_batches(records, batch_size=3)
    assert sorted(record_store.values(), key=lambda record: record.id) == records


async def test_record_store_aset_batches(record_store: RecordStore, records: list[Record]) -> None:
    await record_store.aset_batches(records, batch_size=3)
    result = [record async for record in record_store.avalues()]
    assert sorted(result, key=lambda record: record.id) == records


def test_record_store_tuple_round_trip(store: BaseStore) -> None:
    r"""Test that a record with a tuple is unchanged for
    ``diff_records`` after it goes through a store."""
    records = [Record.from_metadata({"x": (1, 2)})]
    record_store = RecordStore(store)
    record_store.set_many(records)
    loaded = record_store.get_many([records[0].id])
    assert diff_records(records, loaded) == {"added": [], "removed": [], "changed": []}


########################################
#     Tests for the table option       #
########################################


@pytest.mark.parametrize("cls", [SQLiteStore, pytest.param(DuckDBStore, marks=duckdb_available)])
def test_sql_stores_keep_the_tables_apart(cls: type[BaseStore], tmp_path: Path) -> None:
    r"""Test that two stores of one database file with different tables
    share no data."""
    path = tmp_path / "data.db"
    with cls(path) as store:
        store.set("1", {"a": 1})
    with cls(path, table="Other") as store:
        store.set_many({"1": {"a": 2}, "2": {"a": 3}})
        store.set("1", {"b": 1}, on_conflict="merge")
        store.delete("2")
        assert (store.get("1"), store.count()) == ({"a": 2, "b": 1}, 1)


##############################################
#     Tests for the round trip of values     #
##############################################


def test_round_trip_keeps_the_numbers_and_the_order_of_the_keys(store: BaseStore) -> None:
    r"""Test that -0.0, a large float and the order of the keys are read
    back as they were written."""
    value = {"zebra": -0.0, "a": 1e22, "middle": {"y": 1.0, "b": 1}}
    store.set("1", value)
    assert repr(store.get("1")) == repr(value)


########################################
#     Tests for unreadable entries     #
########################################


def write_raw_payload(store: BaseStore, key: str, payload: str | bytes) -> None:
    r"""Replace the payload of an existing key with the client of the
    backend, as another program would."""
    if isinstance(store, RedisStore):
        store.client.set(store._value_prefix + key.encode(), payload)
    elif isinstance(store, LmdbStore):
        data = payload.encode() if isinstance(payload, str) else payload
        with store._env.begin(write=True) as txn:
            txn.put(key.encode(), data)
    elif isinstance(store, FileStore):
        data = payload.encode() if isinstance(payload, str) else payload
        (store._path / _encode_file_name(key, store._extension)).write_bytes(data)
    else:
        mark = "%s" if isinstance(store, PostgresStore) else "?"
        store.connection.execute(
            f'UPDATE "{store._table}" SET value = {mark} WHERE key = {mark}',  # noqa: S608
            (payload, key),
        )


@pytest.fixture(
    params=[param for param in _store_factories() if not param.id.endswith("in_memory")],
)
def corrupt_store(request: pytest.FixtureRequest) -> Generator[BaseStore, None, None]:
    r"""Yield a persistent store whose key ``"2"`` holds a list, written by
    another program."""
    with request.param() as s:
        s.set_many({"1": {"a": 1}, "2": {"a": 2}})
        if s._codec.name == "pickle":
            payload = pickle.dumps([1])
        else:
            payload = b"[1]" if s._codec.binary else "[1]"
        write_raw_payload(s, "2", payload)
        yield s
        s.clear()


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(lambda s: s.get("2"), id="get"),
        pytest.param(lambda s: s.get_many(["1", "2"]), id="get_many"),
        pytest.param(lambda s: s.filter(), id="filter"),
        pytest.param(lambda s: list(s.iter_batches()), id="iter_batches"),
        pytest.param(lambda s: s.set("2", {}, on_conflict="merge"), id="merge"),
    ],
)
def test_unreadable_payload_raises_decode_error(
    corrupt_store: BaseStore, operation: Callable[[BaseStore], Any]
) -> None:
    with pytest.raises(DecodeError, match=r"key\(s\): \['2'\]"):
        operation(corrupt_store)


def test_unreadable_payload_keeps_other_keys_readable(corrupt_store: BaseStore) -> None:
    assert corrupt_store.get("1") == {"a": 1}
