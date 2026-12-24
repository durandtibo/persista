r"""Contain stores."""

from __future__ import annotations

__all__ = [
    "BaseStore",
    "Codec",
    "DuckDBStore",
    "FileStore",
    "InMemoryStore",
    "JsonCodec",
    "LmdbStore",
    "NullStore",
    "OnConflict",
    "PickleCodec",
    "PostgresStore",
    "RedisStore",
    "SQLiteStore",
    "register_scheme",
    "store_from_uri",
]

from typing import TYPE_CHECKING

from coola.utils.imports import lazy_exports

from persista.store.base import BaseStore
from persista.store.codec import Codec, JsonCodec, PickleCodec
from persista.store.file import FileStore
from persista.store.in_memory import InMemoryStore
from persista.store.null import NullStore
from persista.store.registry import register_scheme, store_from_uri
from persista.store.sqlite import SQLiteStore
from persista.store.types import OnConflict

# These stores import an optional library, so they are imported when they
# are used.
if TYPE_CHECKING:
    from persista.store.duckdb import DuckDBStore
    from persista.store.lmdb import LmdbStore
    from persista.store.postgres import PostgresStore
    from persista.store.redis import RedisStore

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "DuckDBStore": "persista.store.duckdb",
        "LmdbStore": "persista.store.lmdb",
        "PostgresStore": "persista.store.postgres",
        "RedisStore": "persista.store.redis",
    },
    globals(),
)
