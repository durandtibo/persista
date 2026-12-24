r"""Contain utilities for optional dependencies.

Each optional library has two functions: ``is_<name>_available``, which
indicates if the library can be imported, and ``check_<name>``, which
raises an error if it cannot. ``is_<name>_available`` imports the
library, so a broken installation counts as missing.
"""

from __future__ import annotations

__all__ = [
    "check_duckdb",
    "check_faker",
    "check_httpx",
    "check_lmdb",
    "check_psycopg",
    "check_redis",
    "check_rich",
    "is_duckdb_available",
    "is_faker_available",
    "is_httpx_available",
    "is_lmdb_available",
    "is_psycopg_available",
    "is_redis_available",
    "is_rich_available",
]

from persista.utils.imports.optional import (
    check_duckdb,
    check_faker,
    check_httpx,
    check_lmdb,
    check_psycopg,
    check_redis,
    check_rich,
    is_duckdb_available,
    is_faker_available,
    is_httpx_available,
    is_lmdb_available,
    is_psycopg_available,
    is_redis_available,
    is_rich_available,
)
