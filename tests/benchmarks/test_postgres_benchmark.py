r"""Benchmarks for the merges of ``PostgresStore``, on a real server.

Set ``PERSISTA_TEST_POSTGRES_URL`` to the server to use. Run them with:

    inv test.benchmark
"""

from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING

import pytest

from persista.store import PostgresStore
from persista.testing.fixtures import psycopg_available
from persista.utils.imports import is_psycopg_available

if is_psycopg_available():
    import psycopg

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from pytest_benchmark.fixture import BenchmarkFixture

POSTGRES_URL = os.environ.get(
    "PERSISTA_TEST_POSTGRES_URL", "postgresql://postgres@localhost:5433/postgres"
)
NUM_WRITERS = 8
NUM_MERGES = 50
TABLE = "benchmark_merge"


@pytest.fixture
def stores() -> Generator[list[PostgresStore], None, None]:
    try:
        psycopg.connect(POSTGRES_URL, connect_timeout=1).close()
    except psycopg.OperationalError:
        pytest.skip("no PostgreSQL server")
    stores = [PostgresStore(POSTGRES_URL, table=TABLE) for _ in range(NUM_WRITERS)]
    for store in stores:
        store.open()
    stores[0].clear()
    yield stores
    for store in stores:
        store.close()


def merge_concurrently(stores: list[PostgresStore], key: Callable[[int, int], str]) -> None:
    r"""Merge from one thread per store.

    Args:
        stores: One store per writer.
        key: The key of the merge ``i`` of the writer ``writer``.
    """

    def write(writer: int) -> None:
        for i in range(NUM_MERGES):
            stores[writer].set(key(writer, i), {f"{writer}-{i}": 1}, on_conflict="merge")

    threads = [threading.Thread(target=write, args=(writer,)) for writer in range(len(stores))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


@psycopg_available
@pytest.mark.timeout(600)
def test_merge_one_key_benchmark(benchmark: BenchmarkFixture, stores: list[PostgresStore]) -> None:
    benchmark.pedantic(
        merge_concurrently,
        args=(stores, lambda _writer, _i: "hot"),
        setup=stores[0].clear,
        rounds=10,
    )
    assert len(stores[0].get("hot")) == NUM_WRITERS * NUM_MERGES


@psycopg_available
@pytest.mark.timeout(600)
def test_merge_distinct_keys_benchmark(
    benchmark: BenchmarkFixture, stores: list[PostgresStore]
) -> None:
    benchmark.pedantic(
        merge_concurrently,
        args=(stores, lambda writer, i: f"{writer}-{i}"),
        setup=stores[0].clear,
        rounds=10,
    )
    assert stores[0].count() == NUM_WRITERS * NUM_MERGES
