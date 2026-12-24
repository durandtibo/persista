r"""Define some pytest fixtures for testing.

`pytest` is required to use these fixtures.
"""

from __future__ import annotations

__all__ = [
    "duckdb_available",
    "duckdb_not_available",
    "faker_available",
    "faker_not_available",
    "httpx_available",
    "httpx_not_available",
    "lmdb_available",
    "lmdb_not_available",
    "psycopg_available",
    "psycopg_not_available",
    "redis_available",
    "redis_not_available",
    "requests_available",
    "requests_not_available",
    "rich_available",
    "rich_not_available",
]

from typing import TYPE_CHECKING

from coola.testing.marks import requires
from coola.utils.imports import module_available

from persista.utils.imports import (
    is_duckdb_available,
    is_faker_available,
    is_httpx_available,
    is_lmdb_available,
    is_psycopg_available,
    is_redis_available,
    is_rich_available,
)

if TYPE_CHECKING:
    import pytest

duckdb_available: pytest.MarkDecorator
duckdb_not_available: pytest.MarkDecorator
duckdb_available, duckdb_not_available = requires(is_duckdb_available(), "duckdb")

faker_available: pytest.MarkDecorator
faker_not_available: pytest.MarkDecorator
faker_available, faker_not_available = requires(is_faker_available(), "faker")

httpx_available: pytest.MarkDecorator
httpx_not_available: pytest.MarkDecorator
httpx_available, httpx_not_available = requires(is_httpx_available(), "httpx")

lmdb_available: pytest.MarkDecorator
lmdb_not_available: pytest.MarkDecorator
lmdb_available, lmdb_not_available = requires(is_lmdb_available(), "lmdb")

psycopg_available: pytest.MarkDecorator
psycopg_not_available: pytest.MarkDecorator
psycopg_available, psycopg_not_available = requires(is_psycopg_available(), "psycopg")

redis_available: pytest.MarkDecorator
redis_not_available: pytest.MarkDecorator
redis_available, redis_not_available = requires(is_redis_available(), "redis")

requests_available: pytest.MarkDecorator
requests_not_available: pytest.MarkDecorator
requests_available, requests_not_available = requires(module_available("requests"), "requests")

rich_available: pytest.MarkDecorator
rich_not_available: pytest.MarkDecorator
rich_available, rich_not_available = requires(is_rich_available(), "rich")
