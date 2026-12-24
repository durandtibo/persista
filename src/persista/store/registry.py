r"""Provide a generic ``BaseStore`` dispatcher that reconstructs a store
from a URI without knowing its concrete class upfront."""

from __future__ import annotations

__all__ = ["register_scheme", "store_from_uri"]

import importlib
from typing import TYPE_CHECKING, Any

from persista.store.file import FileStore
from persista.store.in_memory import InMemoryStore
from persista.store.null import NullStore
from persista.store.sqlite import SQLiteStore
from persista.store.uri import split_uri

if TYPE_CHECKING:
    from persista.store.base import BaseStore

# A class that needs an optional library is named, and imported when its
# scheme is used.
_SCHEMES: dict[str, type[BaseStore] | str] = {
    "memory": InMemoryStore,
    "null": NullStore,
    "file+json": FileStore,
    "file+pickle": FileStore,
    "sqlite": SQLiteStore,
    "sqlite+pickle": SQLiteStore,
    "duckdb": "DuckDBStore",
    "duckdb+pickle": "DuckDBStore",
    "lmdb": "LmdbStore",
    "lmdb+pickle": "LmdbStore",
    "postgresql": "PostgresStore",
    "postgres": "PostgresStore",
    "redis": "RedisStore",
    "rediss": "RedisStore",
    "unix": "RedisStore",
}


# The backends whose scheme carries the name of the codec after "+".
_CODEC_SCHEMES: dict[str, type[BaseStore] | str] = {
    "file": FileStore,
    "sqlite": SQLiteStore,
    "duckdb": "DuckDBStore",
    "lmdb": "LmdbStore",
}


def _resolve_store_class(store_cls: type[BaseStore] | str) -> type[BaseStore]:
    """Return a store class of the registry.

    Args:
        store_cls: A class, or the name of a class of
            :mod:`persista.store`.

    Returns:
        The class. A name imports the module of the class.
    """
    if isinstance(store_cls, str):
        return getattr(importlib.import_module("persista.store"), store_cls)
    return store_cls


def register_scheme(scheme: str, store_cls: type[BaseStore]) -> None:
    """Register a store class for a URI scheme used by
    :func:`store_from_uri`.

    Args:
        scheme: The URI scheme to associate with ``store_cls``, e.g.
            ``"memory"``. Its case is ignored, as in a URI. Overwrites
            any class already registered for this scheme.
        store_cls: The ``BaseStore`` subclass to dispatch to for
            ``scheme``. Must implement ``from_uri``.

    Example:
        ```pycon
        >>> from persista.store import InMemoryStore
        >>> from persista.store.registry import register_scheme
        >>> register_scheme("memory", InMemoryStore)

        ```
    """
    # urlsplit lowercases the scheme of a URI.
    _SCHEMES[scheme.lower()] = store_cls


def store_from_uri(uri: str, **kwargs: Any) -> BaseStore:
    """Reconstruct a :class:`~persista.store.BaseStore` from a URI.

    Dispatches on ``uri``'s scheme to the matching store class's
    :meth:`~persista.store.base.BaseStore.from_uri`. The returned
    store supports both sync and async access.

    A URI says where the data is, not how the store was configured: the
    options that are not given have their default values, so a
    ``redis://`` URI gives a :class:`~persista.store.RedisStore` with the
    default codec and namespace unless ``codec=`` or ``namespace=`` is
    passed. See :meth:`~persista.store.base.BaseStore.from_uri` for the
    other limitations of the URIs.

    The built-in schemes are ``memory``, ``null``, ``file+json``,
    ``file+pickle``, ``sqlite``, ``sqlite+pickle``, ``duckdb``,
    ``duckdb+pickle``, ``lmdb``, ``lmdb+pickle``, ``postgresql``,
    ``postgres``, ``redis``, ``rediss`` and ``unix`` (a Redis server on
    a Unix socket). The local stores also accept ``<backend>+<name>`` for
    any other codec name: pass the codec as ``codec=``.

    Args:
        uri: A URI produced by some ``BaseStore`` subclass's
            ``to_uri()``.
        **kwargs: The options of the store, forwarded to the
            ``from_uri`` method of its class, such as ``read_only`` or
            ``table``.

    Returns:
        A new store instance, not opened: use it in a ``with`` block, or
        call ``open``/``aopen``.

    Raises:
        ValueError: If ``uri`` cannot be parsed or its scheme is not
            registered, or if the matched class rejects ``uri``. The
            messages of persista do not quote the URI, which can contain
            a password.
        TypeError: If an argument of ``kwargs`` is not an option of the
            store.

    Example:
        ```pycon
        >>> import tempfile
        >>> from persista.store import FileStore, store_from_uri
        >>> with tempfile.TemporaryDirectory() as tmpdir:
        ...     with FileStore(tmpdir) as store:
        ...         store.set("key", {"value": 1})
        ...         uri = store.to_uri()
        ...     with store_from_uri(uri) as restored:
        ...         print(restored.get("key"))
        ...
        {'value': 1}

        ```
    """
    scheme = split_uri(uri).scheme
    store_cls = _SCHEMES.get(scheme)
    if store_cls is None:
        # The local stores carry the name of their codec after "+".
        backend, separator, _ = scheme.partition("+")
        store_cls = _CODEC_SCHEMES.get(backend) if separator else None
    if store_cls is None:
        # The URI is not quoted: it can contain a password.
        msg = f"No store registered for scheme {scheme!r}"
        raise ValueError(msg)
    return _resolve_store_class(store_cls).from_uri(uri, **kwargs)
