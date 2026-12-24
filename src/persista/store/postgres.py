r"""Provide a PostgreSQL-backed implementation of ``BaseStore``."""

from __future__ import annotations

__all__ = ["MAX_KEY_BYTES", "PostgresStore"]

import asyncio
import contextlib
import functools
import logging
import re
import secrets
import time
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote, urlencode

from coola.display import MultilineDisplayMixin

from persista.store.base import BaseStore
from persista.store.loop_clients import LoopClients
from persista.store.sql import build_where, can_push_down, validate_table_layout
from persista.store.validation import validate_field_name, validate_is_open, validate_table_name
from persista.utils.imports import check_psycopg, is_psycopg_available

if TYPE_CHECKING:
    from collections.abc import (
        AsyncGenerator,
        Awaitable,
        Callable,
        Iterable,
        Iterator,
        Mapping,
        Sequence,
    )
    from typing import LiteralString, Self

    from persista.store.codec import Codec
    from persista.store.types import Payload, Plan

    # The positional parameters of a query.
    _Params = tuple[Any, ...]

if TYPE_CHECKING or is_psycopg_available():
    import psycopg
    import psycopg.conninfo
    from psycopg import sql
else:  # pragma: no cover
    from persista.utils.fallback.psycopg import psycopg, sql

logger: logging.Logger = logging.getLogger(__name__)

# The longest key, in UTF-8 bytes. An entry of a B-tree index, such as the
# one of the primary key, takes at most 2704 bytes with the default page
# size of 8 kB, 12 of which are not the key. PostgreSQL compresses the
# long entries, so its index accepts some longer keys, depending on their
# content: they are rejected too.
MAX_KEY_BYTES = 2692

# The longest name that PostgreSQL does not truncate.
_MAX_TABLE_NAME_LENGTH = 63

# The first number of the advisory locks that serialize the creation of a
# table.
_CREATE_LOCK_SPACE = 0x70657274

# The isolation level of the statements that run outside a transaction.
_SET_ISOLATION = "SET default_transaction_isolation = 'read committed'"

# The first statement of a transaction that reads before it writes: a
# change committed after its read makes its write fail, and it runs again.
_SET_REPEATABLE_READ = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"

# The longest pause, in milliseconds, before a transaction runs again.
_MAX_RETRY_DELAY_MS = 100

# Number of keys that filter() and keys() read at a time.
_SCAN_BATCH_SIZE = 256

# The name of the server-side cursor of filter().
_FILTER_CURSOR = "persista_filter"

_URL_SCHEMES = frozenset({"postgres", "postgresql"})

# How a JSON document writes a NUL character in a string.
_NUL_ESCAPE = chr(92) + "u0000"

# That escape, after an even number of backslashes: otherwise its backslash
# is itself escaped.
_JSON_NUL = re.compile(r"(?<!\\)(?:\\\\)*" + re.escape(_NUL_ESCAPE))

# A string of a JSON document, or a number written with a positive
# exponent. The strings are matched so that their content is skipped.
_JSON_STRING_OR_LARGE_NUMBER = re.compile(r'("[^"\\]*(?:\\.[^"\\]*)*")|(-?\d+(?:\.\d+)?e\+\d+)')


class PostgresStore(BaseStore, MultilineDisplayMixin):
    r"""A PostgreSQL-backed key-value store.

    The values are kept in a table with two columns: ``key``, a ``TEXT``
    primary key, and ``value``, whose type depends on the codec. With the
    default :class:`~persista.store.JsonCodec`, the column is ``JSONB``,
    which any PostgreSQL client can query, and :meth:`filter` uses it to
    read only the values that may match a condition on a string or an
    integer (see :func:`~persista.store.sql.select_push_down_fields`).
    With a :class:`~persista.store.PickleCodec`, it is ``BYTEA``: the
    values keep their Python types, and :meth:`filter` reads every
    value.

    Opening the store creates the table if it does not exist, in the first
    schema of the search path. It raises ``ValueError`` if an existing table
    does not have exactly the columns of the codec.

    Limits, which raise ``ValueError`` before anything is written:

    - a key must be valid Unicode without a NUL character, and have at
      most 2692 bytes in UTF-8, the largest size that the index of the
      primary key accepts whatever the content of the key (with the
      default page size). Every method that takes a key checks it;
    - with the JSON codec, a string of a value must not contain a NUL
      character, which ``JSONB`` cannot keep.

    ``JSONB`` also keeps the numbers as decimals, so ``-0.0`` is read back as
    ``0.0``, and it does not keep the order of the keys of a ``dict``.

    ``raise``, ``skip`` and ``merge`` are atomic against every writer of
    the table, including other programs: the existing values are read and
    written in one ``REPEATABLE READ`` transaction, which runs again, after
    a short random pause, if another transaction changed one of its keys in
    between. No advisory lock is taken, so writers of different keys do not
    wait for each other, but many writers of the same keys repeat their
    work. An overwrite, a delete and :meth:`clear` are single statements,
    run again if the server reports a deadlock.

    The sync methods use one connection, protected by the lock of the
    instance, which is replaced if it is found closed (e.g. after a network
    error): the call that finds the error fails, and the next one connects
    again. The async methods use a ``psycopg.AsyncConnection``, without
    threads, which runs one operation at a time, so their transactions
    cannot nest. The async connection is created by the first async call
    in an event loop, belongs to that loop, and is only used by it:
    another event loop gets its own connection. It is closed by
    :meth:`aclose` in its loop, or when its loop shuts down its
    asynchronous generators, which ``asyncio.run`` does before it returns.
    :meth:`close` raises ``RuntimeError`` while an async connection is open:
    call ``await store.aclose()`` instead.

    An iteration reads the pairs in the order of the keys, with one query
    per batch, and keeps no transaction open between two batches. A pair
    written during the iteration may or may not be yielded.

    Args:
        conninfo: The connection string or URI passed to
            ``psycopg.connect`` (e.g.
            ``"postgresql://user:pass@localhost/dbname"``).
        codec: The codec of the values, a
            :class:`~persista.store.JsonCodec` (default) or a
            :class:`~persista.store.PickleCodec`. Decoding a pickle
            payload can execute arbitrary code: only use it with a
            trusted database.
        table: The name of the table of the store: letters, digits and
            underscores, not starting with a digit, at most 63 characters.
            Its case is significant.
        read_only: If ``True``, every write raises ``PermissionError``,
            and opening the store raises ``ValueError`` if the table does
            not exist, instead of creating it.
        **kwargs: Additional keyword arguments of ``psycopg.connect`` and of
            its async equivalent, such as ``connect_timeout``.

    Raises:
        RuntimeError: If the ``psycopg`` package is not installed.
        ValueError: If the codec or the table name is not supported.

    Example:
        ```pycon
        >>> from persista.store import PostgresStore
        >>> with PostgresStore(  # doctest: +SKIP
        ...     "postgresql://user:pass@localhost/dbname"
        ... ) as store:
        ...     store.set_many(
        ...         {
        ...             "1": {"title": "Intro to Python", "author": "Alice"},
        ...             "2": {"title": "Advanced Python", "author": "Alice"},
        ...         }
        ...     )
        ...     len(store.filter(author="Alice"))
        ...
        2

        ```

        A pickle codec keeps Python types, in another table:

        ```pycon
        >>> from persista.store import PickleCodec, PostgresStore
        >>> with PostgresStore(  # doctest: +SKIP
        ...     "postgresql://user:pass@localhost/dbname", codec=PickleCodec(), table="tags"
        ... ) as store:
        ...     store.set("1", {"tags": {"python"}})
        ...     store.get("1")
        ...
        {'tags': {'python'}}

        ```
    """

    # No other task of the loop can create a new async connection between
    # the moment aclose() closes it and the moment it closes the store.
    _close_in_event_loop = True

    def __init__(
        self,
        conninfo: str,
        *,
        codec: Codec | None = None,
        read_only: bool = False,
        table: str = "store",
        **kwargs: Any,
    ) -> None:
        check_psycopg()
        validate_table_name(table)
        if len(table) > _MAX_TABLE_NAME_LENGTH:
            msg = (
                f"Invalid table name: {table!r}. PostgreSQL keeps at most "
                f"{_MAX_TABLE_NAME_LENGTH} characters"
            )
            raise ValueError(msg)
        super().__init__(codec=codec, read_only=read_only)
        self._conninfo = conninfo
        self._table = table
        self._kwargs = kwargs
        self._value_type = _value_column_type(self._codec)
        # The name of the table, as a SQL identifier.
        self._regclass = f'"{table}"'
        self._conn: psycopg.Connection | None = None
        # The name of the unique index of the primary key, known once the
        # store is open.
        self._primary_key = ""
        self._aclients: LoopClients[_AsyncConnection] = LoopClients(
            self._create_async_connection,
            owner=type(self).__name__,
            abandon=_AsyncConnection.abandon,
        )

    @property
    def connection(self) -> psycopg.Connection:
        r"""Return the underlying sync psycopg connection.

        This is not part of the regular store API. It is meant for
        debugging or running specific commands. The store must be open. A
        connection that is closed, for example after a network error, is
        replaced by a new one.

        Raises:
            RuntimeError: If the store is not open.
        """
        if self._conn is None:
            msg = f"{type(self).__name__} is not open."
            raise RuntimeError(msg)
        if self._conn.closed:
            logger.info("Reconnecting to Postgres for table %s", self._table)
            self._conn = self._connect()
        return self._conn

    def to_uri(self) -> str:
        r"""Return a URI of the database.

        A connection string that is already a URI is returned as is, and
        a keyword/value connection string is turned into a URI. The URI
        contains the password if the connection string has one: treat it
        as a secret. It does not describe the table, the codec or the
        other arguments of the constructor.

        Returns:
            The URI.

        Raises:
            ValueError: If a keyword/value connection string cannot be
                read. The message does not quote it.
        """
        scheme, separator, _ = self._conninfo.partition("://")
        if separator and scheme.lower() in _URL_SCHEMES:
            return self._conninfo
        # The errors of the client library can quote the password.
        _validate_conninfo(self._conninfo)
        return _conninfo_to_uri(self._conninfo)

    @classmethod
    def from_uri(cls, uri: str, **kwargs: Any) -> Self:
        r"""Reconstruct a store from a URI produced by :meth:`to_uri`.

        The URI does not describe the table, the codec or the other
        arguments of the constructor: pass them again, otherwise the new
        store uses the table ``store`` and the
        :class:`~persista.store.JsonCodec`.

        Args:
            uri: A PostgreSQL connection URI.
            **kwargs: The keyword arguments of the constructor, such as
                ``codec`` or ``table``.

        Returns:
            A new store instance, not opened.
        """
        return cls(uri, **kwargs)

    ######################
    #     Primitives     #
    ######################

    def _open(self) -> None:
        check_psycopg()
        _validate_conninfo(self._conninfo)
        self._build_queries()
        self._conn = self._connect()
        self._init_schema()

    def _close(self) -> None:
        if self._conn is None:
            return
        logger.info("Closing Postgres connection for table %s", self._table)
        self._conn.close()
        self._conn = None

    def _get_many(self, keys: list[str]) -> dict[str, Payload]:
        _validate_keys(keys)
        return dict(self._fetch(*self._read_statement(keys)))

    def _put_many(self, items: dict[str, Payload]) -> None:
        _validate_keys(list(items))
        statement = self._upsert_statement(items)
        self._run_until_no_conflict(lambda: self.connection.execute(*statement))
        logger.debug("Added/replaced %d key-value pair(s)", len(items))

    def _update(self, keys: list[str], plan: Plan) -> None:
        _validate_keys(keys)

        def transaction() -> None:
            connection = self.connection
            with connection.transaction():
                connection.execute(_SET_REPEATABLE_READ)
                existing = dict(connection.execute(*self._read_statement(keys)).fetchall())
                for statement in self._plan_statements(plan(existing), existing):
                    connection.execute(*statement)

        self._run_until_no_conflict(transaction)

    def _delete_many(self, keys: list[str]) -> None:
        _validate_keys(keys)
        self._run_until_no_conflict(lambda: self.connection.execute(self._delete, (sorted(keys),)))

    def _clear(self) -> None:
        self._run_until_no_conflict(lambda: self.connection.execute(self._delete_all))

    def _count(self) -> int:
        return self._fetch(self._select_count)[0][0]

    def _contains_many(self, keys: list[str]) -> set[str]:
        _validate_keys(keys)
        return {row[0] for row in self._fetch(self._select_keys, (keys,))}

    def _iter_batches(self, batch_size: int) -> Iterator[dict[str, Payload]]:
        # Keyset pagination: a row deleted or written between two batches
        # does not move the other rows, unlike with OFFSET.
        rows = self._fetch(self._select_first_batch, (batch_size,))
        while rows:
            yield dict(rows)
            if len(rows) < batch_size:
                return
            rows = self._fetch(self._select_next_batch, (rows[-1][0], batch_size))

    def _iter_key_batches(self, batch_size: int) -> Iterator[list[str]]:
        # As _iter_batches, without reading the values.
        rows = self._fetch(self._select_first_keys, (batch_size,))
        while rows:
            yield [row[0] for row in rows]
            if len(rows) < batch_size:
                return
            rows = self._fetch(self._select_next_keys, (rows[-1][0], batch_size))

    def _filter(
        self,
        fields: Mapping[str, Any],
        select: Callable[[Mapping[str, Payload]], dict[str, dict[str, Any]]],
    ) -> dict[str, dict[str, Any]]:
        matches: dict[str, dict[str, Any]] = {}
        with self._guard:
            validate_is_open(self)
            query, params = self._filter_statement(fields)
            connection = self.connection
            # A server-side cursor only exists in a transaction.
            with connection.transaction(), connection.cursor(name=_FILTER_CURSOR) as cursor:
                cursor.execute(query, params)
                while rows := cursor.fetchmany(_SCAN_BATCH_SIZE):
                    matches.update(select(dict(rows)))
        return matches

    ############################
    #     Async primitives     #
    ############################

    async def _aget_many(self, keys: list[str]) -> dict[str, Payload]:
        _validate_keys(keys)
        return dict(await self._afetch(*self._read_statement(keys)))

    async def _aput_many(self, items: dict[str, Payload]) -> None:
        _validate_keys(list(items))
        statement = self._upsert_statement(items)

        async def upsert() -> None:
            async with self._async_connection() as connection:
                await connection.execute(*statement)

        await self._arun_until_no_conflict(upsert)
        logger.debug("Added/replaced %d key-value pair(s)", len(items))

    async def _aupdate(self, keys: list[str], plan: Plan) -> None:
        _validate_keys(keys)

        async def transaction() -> None:
            async with self._async_connection() as connection, connection.transaction():
                await connection.execute(_SET_REPEATABLE_READ)
                cursor = await connection.execute(*self._read_statement(keys))
                existing = dict(await cursor.fetchall())
                for statement in self._plan_statements(plan(existing), existing):
                    await connection.execute(*statement)

        await self._arun_until_no_conflict(transaction)

    async def _adelete_many(self, keys: list[str]) -> None:
        _validate_keys(keys)

        async def delete() -> None:
            async with self._async_connection() as connection:
                await connection.execute(self._delete, (sorted(keys),))

        await self._arun_until_no_conflict(delete)

    async def _aclear(self) -> None:
        async def delete() -> None:
            async with self._async_connection() as connection:
                await connection.execute(self._delete_all)

        await self._arun_until_no_conflict(delete)

    async def _acount(self) -> int:
        return (await self._afetch(self._select_count))[0][0]

    async def _acontains_many(self, keys: list[str]) -> set[str]:
        _validate_keys(keys)
        return {row[0] for row in await self._afetch(self._select_keys, (keys,))}

    async def _aiter_batches(self, batch_size: int) -> AsyncGenerator[dict[str, Payload]]:
        rows = await self._afetch(self._select_first_batch, (batch_size,))
        while rows:
            yield dict(rows)
            # The store may have been closed while the caller had the batch.
            validate_is_open(self)
            if len(rows) < batch_size:
                return
            rows = await self._afetch(self._select_next_batch, (rows[-1][0], batch_size))

    async def _aiter_key_batches(self, batch_size: int) -> AsyncGenerator[list[str]]:
        rows = await self._afetch(self._select_first_keys, (batch_size,))
        while rows:
            yield [row[0] for row in rows]
            validate_is_open(self)
            if len(rows) < batch_size:
                return
            rows = await self._afetch(self._select_next_keys, (rows[-1][0], batch_size))

    async def _afilter(
        self,
        fields: Mapping[str, Any],
        select: Callable[[Mapping[str, Payload]], dict[str, dict[str, Any]]],
    ) -> dict[str, dict[str, Any]]:
        matches: dict[str, dict[str, Any]] = {}
        query, params = self._filter_statement(fields)
        async with (
            self._async_connection() as connection,
            connection.transaction(),
            connection.cursor(name=_FILTER_CURSOR) as cursor,
        ):
            await cursor.execute(query, params)
            while rows := await cursor.fetchmany(_SCAN_BATCH_SIZE):
                matches.update(select(dict(rows)))
        return matches

    async def _aclose(self) -> None:
        await self._aclients.aclose()

    def _check_close(self) -> None:
        self._aclients.check_none_open()

    ###########################
    #     Template helpers    #
    ###########################

    def _query(self, template: LiteralString, **parts: sql.Composable) -> sql.Composed:
        r"""Build a query on the table of the store.

        Args:
            template: The query, with a ``{table}`` placeholder and one
                placeholder per part.
            **parts: The SQL fragments of the other placeholders. They must
                not contain data given by a user.

        Returns:
            The query, with the quoted name of the table.
        """
        return sql.SQL(template).format(table=sql.Identifier(self._table), **parts)

    def _build_queries(self) -> None:
        r"""Build the queries of the table of the store, with the
        ``sql`` module of psycopg."""
        # JSONB is read as text, which the codec decodes.
        value: LiteralString = "value::text" if self._value_type == "JSONB" else "value"
        # The type of the array of the values of a write.
        array: LiteralString = "bytea[]" if self._value_type == "BYTEA" else "text[]"
        types: dict[str, LiteralString] = {"JSONB": "jsonb", "BYTEA": "bytea", "TEXT": "text"}
        value_type = types[self._value_type]
        parts: dict[str, sql.Composable] = {
            "value": sql.SQL(value),
            "value_type": sql.SQL(value_type),
        }
        query = functools.partial(self._query, **parts)
        select: LiteralString = "SELECT key, {value} FROM {table}"
        self._create_table = query(
            "CREATE TABLE IF NOT EXISTS {table} (key TEXT PRIMARY KEY, value {value_type} NOT NULL)"
        )
        self._select = query(select)
        self._select_one = query(select + " WHERE key = %s")
        self._select_many = query(select + " WHERE key = ANY(%s)")
        self._select_first_batch = query(select + " ORDER BY key LIMIT %s")
        self._select_next_batch = query(select + " WHERE key > %s ORDER BY key LIMIT %s")
        self._select_keys = query("SELECT key FROM {table} WHERE key = ANY(%s)")
        self._select_first_keys = query("SELECT key FROM {table} ORDER BY key LIMIT %s")
        self._select_next_keys = query(
            "SELECT key FROM {table} WHERE key > %s ORDER BY key LIMIT %s"
        )
        self._delete = query("DELETE FROM {table} WHERE key = ANY(%s)")
        self._delete_all = query("DELETE FROM {table}")
        self._select_count = query("SELECT COUNT(*) FROM {table}")

        # The writes of one pair, and of several pairs, whose keys and
        # values are two arrays.
        rows: LiteralString = "unnest(%b::text[], %b::{array}) AS rows (key, value)"
        rows_part = sql.SQL(rows).format(array=sql.SQL(array))
        query = functools.partial(self._query, rows=rows_part, **parts)
        insert_one: LiteralString = "INSERT INTO {table} (key, value) VALUES (%s, %s::{value_type})"
        insert_many: LiteralString = (
            "INSERT INTO {table} (key, value) SELECT rows.key, rows.value::{value_type} FROM {rows}"
        )
        on_conflict: LiteralString = " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
        self._upsert_one = query(insert_one + on_conflict)
        self._upsert_many = query(insert_many + on_conflict)
        self._insert_many = query(insert_many)
        self._update_many = query(
            "UPDATE {table} AS target SET value = rows.value::{value_type} "
            "FROM {rows} WHERE target.key = rows.key"
        )

    def _init_schema(self) -> None:
        r"""Create the table of the store if needed, and check that it
        matches the codec.

        Raises:
            ValueError: If the existing table does not match the codec,
                or if a read-only store has no table.
        """
        columns = self._table_columns()
        if not columns:
            if self._read_only:
                msg = f"The database has no table {self._table!r}"
                raise ValueError(msg)
            # Two sessions that create the same table at the same time can
            # fail, even with IF NOT EXISTS: make them wait for each other.
            with self.connection.transaction():
                self.connection.execute(
                    "SELECT pg_advisory_xact_lock(%s, hashtext(%s))",
                    (_CREATE_LOCK_SPACE, self._table),
                )
                self.connection.execute(self._create_table)
            columns = self._table_columns()
        validate_table_layout(
            columns,
            codec=self._codec,
            key_type="TEXT",
            database=_redact_conninfo(self._conninfo, self._kwargs),
            table=self._table,
            value_type=self._value_type,
        )
        rows = self._fetch(
            "SELECT c.relname::text FROM pg_index AS i "
            "JOIN pg_class AS c ON c.oid = i.indexrelid "
            "WHERE i.indrelid = to_regclass(%s) AND i.indisprimary",
            (self._regclass,),
        )
        self._primary_key = rows[0][0]

    def _table_columns(self) -> list[tuple[str, str, bool]]:
        r"""Describe the columns of the table of the store.

        The table is the one that the queries of the store use, which
        depends on the search path.

        Returns:
            The ``(name, type, is_primary_key)`` of each column, or an
            empty list if the table does not exist.
        """
        return self._fetch(
            "SELECT a.attname::text, format_type(a.atttypid, a.atttypmod), "
            "COALESCE(a.attnum = ANY(i.indkey), FALSE) "
            "FROM pg_attribute AS a "
            "LEFT JOIN pg_index AS i ON i.indrelid = a.attrelid AND i.indisprimary "
            "WHERE a.attrelid = to_regclass(%s) AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY a.attnum",
            (self._regclass,),
        )

    def _fetch(
        self, query: LiteralString | sql.Composed, params: Sequence[Any] | None = None
    ) -> list[Any]:
        r"""Run a query and read all its rows.

        Args:
            query: The query.
            params: The values of its parameters.

        Returns:
            The rows.
        """
        return self.connection.execute(query, params).fetchall()

    async def _afetch(
        self, query: LiteralString | sql.Composed, params: Sequence[Any] | None = None
    ) -> list[Any]:
        r"""Async equivalent of :meth:`_fetch`.

        Args:
            query: The query.
            params: The values of its parameters.

        Returns:
            The rows.

        Raises:
            RuntimeError: If the store is closed or being closed.
        """
        holder = self._async_connection()
        async with holder as connection:
            cursor = await connection.execute(query, params)
            return await cursor.fetchall()

    def _read_statement(self, keys: list[str]) -> tuple[sql.Composed, tuple[Any, ...]]:
        r"""Build the statement that reads some keys.

        Args:
            keys: The keys to read. It must not be empty.

        Returns:
            The query and its parameters.
        """
        if len(keys) == 1:
            return self._select_one, (keys[0],)
        return self._select_many, (keys,)

    def _rows(self, items: Mapping[str, Payload]) -> tuple[list[str], list[Payload]]:
        r"""Return the keys and the values of pairs, as the table keeps
        them.

        Args:
            items: The payloads to write, keyed by their unique key.

        Returns:
            The keys, sorted, so that two writers lock the rows in the same
            order, and their values.

        Raises:
            ValueError: If the table cannot keep a payload.
        """
        keys = sorted(items)
        values: Iterable[Payload] = (items[key] for key in keys)
        if self._value_type == "JSONB":
            values = map(_to_jsonb, values)
        elif self._value_type == "TEXT":
            values = map(_validate_text, values)
        return keys, list(values)

    def _upsert_statement(self, items: Mapping[str, Payload]) -> tuple[sql.Composed, _Params]:
        r"""Build the statement that adds or replaces pairs.

        Args:
            items: The payloads to write, keyed by their unique key. It
                must not be empty.

        Returns:
            The query and its parameters.

        Raises:
            ValueError: If the table cannot keep a payload.
        """
        keys, values = self._rows(items)
        if len(keys) == 1:
            return self._upsert_one, (keys[0], values[0])
        return self._upsert_many, (keys, values)

    def _plan_statements(
        self, items: Mapping[str, Payload], existing: Mapping[str, Payload]
    ) -> list[tuple[sql.Composed, _Params]]:
        r"""Build the statements that write the result of a plan.

        The existing keys are updated and the others are inserted, without
        ``ON CONFLICT``: a key that another transaction added or removed
        since the read makes a statement fail.

        Args:
            items: The payloads to write, keyed by their unique key.
            existing: The payloads of the keys that were read.

        Returns:
            The statements, none for no item.

        Raises:
            ValueError: If the table cannot keep a payload.
        """
        statements: list[tuple[sql.Composed, _Params]] = []
        updated = {key: payload for key, payload in items.items() if key in existing}
        inserted = {key: payload for key, payload in items.items() if key not in existing}
        if updated:
            statements.append((self._update_many, self._rows(updated)))
        if inserted:
            statements.append((self._insert_many, self._rows(inserted)))
        return statements

    def _is_conflict(self, error: BaseException) -> bool:
        r"""Indicate whether an error is a conflict with another
        transaction, which running again solves.

        Args:
            error: The error of a statement.

        Returns:
            ``True`` for a serialization failure, a deadlock, or a key that
            another transaction added. ``False`` for the violation of
            another unique index of the table, which would happen again.
        """
        if isinstance(error, psycopg.errors.UniqueViolation):
            return error.diag.constraint_name == self._primary_key
        return isinstance(
            error, (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected)
        )

    def _run_until_no_conflict(self, operation: Callable[[], object]) -> None:
        r"""Run an operation, and run it again while it conflicts with
        other transactions.

        Args:
            operation: A function that runs a statement or a transaction,
                which the server rolls back if it fails.
        """
        attempt = 0
        while True:
            try:
                operation()
            except psycopg.Error as error:
                if not self._is_conflict(error):
                    raise
            else:
                return
            time.sleep(_retry_delay(attempt))
            attempt += 1

    async def _arun_until_no_conflict(self, operation: Callable[[], Awaitable[object]]) -> None:
        r"""Async equivalent of :meth:`_run_until_no_conflict`.

        Args:
            operation: A function that runs a statement or a transaction.
                The pause is outside of it, so it can hold the connection.
        """
        attempt = 0
        while True:
            try:
                await operation()
            except psycopg.Error as error:
                if not self._is_conflict(error):
                    raise
            else:
                return
            await asyncio.sleep(_retry_delay(attempt))
            attempt += 1

    def _connect(self) -> psycopg.Connection:
        r"""Open a sync connection to the database.

        Returns:
            The connection, in autocommit mode.
        """
        connection = psycopg.connect(self._conninfo, autocommit=True, **self._kwargs)
        try:
            # The single statements must not fail with a serialization
            # error, whatever the default of the server.
            connection.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            connection.execute(_SET_ISOLATION)
        except BaseException:
            connection.close()
            raise
        return connection

    @contextlib.asynccontextmanager
    async def _async_connection(self) -> AsyncGenerator[psycopg.AsyncConnection]:
        r"""Hold the async connection of the running event loop,
        connecting it if needed.

        The other calls of the loop that need it wait until the block ends,
        so the block must not ask for it again.

        Yields:
            The connection.

        Raises:
            RuntimeError: If the store is closed or being closed.
        """
        validate_is_open(self)
        with await self._aclients.get() as client:
            async with client.exclusive() as connection:
                # The store may have been closed while the call was waiting.
                validate_is_open(self)
                yield connection

    def _create_async_connection(self) -> _AsyncConnection:
        r"""Create the holder of the async connection of an event loop,
        which is not connected yet.

        Returns:
            A new holder.
        """
        return _AsyncConnection(self._connect_async)

    async def _connect_async(self) -> psycopg.AsyncConnection:
        r"""Open an async connection to the database.

        Returns:
            The connection.
        """
        connection = await psycopg.AsyncConnection.connect(
            self._conninfo, autocommit=True, **self._kwargs
        )
        try:
            await connection.set_isolation_level(psycopg.IsolationLevel.READ_COMMITTED)
            await connection.execute(_SET_ISOLATION)
        except BaseException:
            await connection.close()
            raise
        return connection

    def _filter_condition(self, field: str, value: str | int) -> tuple[str, list[Any]]:
        r"""Build the SQL condition that selects the rows whose JSON
        value may have a field equal to a value.

        A string is compared with the text of the field, which uses a
        B-tree index on ``(value->>'field')``. An integer is searched with
        the containment operator, which compares the ``JSONB`` numbers by
        their value, however they are written (``1`` or ``1.0``), and uses
        a GIN index on ``value``. It does not select a number that another
        program wrote with more digits than a float keeps (such as
        ``0.99999999999999999999``): ``PostgresStore`` writes none.

        Args:
            field: The name of the field.
            value: The value, as selected by
                :func:`~persista.store.sql.select_push_down_fields`.

        Returns:
            A condition that is true for every row whose field is equal to
            ``value``, and the values of its parameters.

        Raises:
            ValueError: If ``field`` cannot be safely interpolated into SQL.
        """
        validate_field_name(field)
        # The expressions of the documented indexes: they must not change.
        if isinstance(value, int):
            return "value @> %s::jsonb", [f'{{"{field}": {value}}}']
        return f"value->>'{field}' = %s::text", [value]

    def _filter_statement(self, fields: Mapping[str, Any]) -> tuple[sql.Composed, list[Any] | None]:
        r"""Build the query that selects the pairs that may match a
        filter.

        Args:
            fields: The value that each field must be equal to.

        Returns:
            The query and its parameters.
        """
        if not can_push_down(self._codec):
            return self._select, None
        where, params = build_where(fields, self._filter_condition)
        if not where:
            return self._select, None
        # The field names are validated, and the values are parameters.
        condition = sql.SQL(cast("LiteralString", where))
        return sql.SQL(" WHERE ").join([self._select, condition]), params

    def _display_fields(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "conninfo": _redact_conninfo(self._conninfo, self._kwargs),
            "table": self._table,
            "closed": self.closed,
        }
        if self._codec.name != "json":
            kwargs["codec"] = self._codec
        if self._read_only:
            kwargs["read_only"] = True
        return kwargs


class _AsyncConnection:
    r"""Hold the async connection of one event loop, which one operation
    at a time can use.

    Args:
        connect: A function that opens a connection. It is called by the
            first operation, and again after a connection was discarded.
    """

    def __init__(self, connect: Callable[[], Awaitable[psycopg.AsyncConnection]]) -> None:
        self._connect = connect
        self._connection: psycopg.AsyncConnection | None = None
        self._lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def exclusive(self) -> AsyncGenerator[psycopg.AsyncConnection]:
        r"""Use the connection while no other operation uses it.

        A connection that is broken, or still in a transaction, when the
        block ends (e.g. after a network error) is closed, and the next
        operation opens a new one.

        Yields:
            The open connection.
        """
        # The lock is what keeps two transactions from being nested.
        lock = self._lock
        async with lock:
            if self._connection is None or self._connection.closed:
                self._connection = await self._connect()
            connection = self._connection
            try:
                yield connection
            finally:
                if (
                    connection.closed
                    or connection.info.transaction_status != psycopg.pq.TransactionStatus.IDLE
                ):
                    self._connection = None
                    await connection.close()

    async def aclose(self) -> None:
        r"""Close the connection, if it is open."""
        connection, self._connection = self._connection, None
        if connection is not None:
            await connection.close()

    def abandon(self) -> None:
        r"""Close the socket of the connection without an event loop,
        for a connection whose event loop is closed."""
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.pgconn.finish()


def _retry_delay(attempt: int) -> float:
    r"""Return the pause before a transaction runs again.

    Args:
        attempt: The number of pauses already made.

    Returns:
        A random number of seconds, at most ``2**attempt`` milliseconds and
        at most 0.1 second, so that the writers that conflicted do not
        conflict again.
    """
    limit = min(2 ** min(attempt, 10), _MAX_RETRY_DELAY_MS)
    return secrets.randbelow(limit * 1000 + 1) / 1_000_000


def _validate_keys(keys: list[str]) -> None:
    r"""Check that the table can keep some keys.

    Args:
        keys: The keys.

    Raises:
        ValueError: If a key contains a NUL character or a lone surrogate,
            or has more than :data:`MAX_KEY_BYTES` bytes in UTF-8.
    """
    for key in keys:
        try:
            size = len(key.encode())
        except UnicodeEncodeError as exc:
            msg = (
                "A key of PostgresStore must be valid Unicode, but it has a lone surrogate: "
                f"{key!r}"
            )
            raise ValueError(msg) from exc
        if size > MAX_KEY_BYTES:
            msg = (
                f"A key of PostgresStore has at most {MAX_KEY_BYTES} bytes in UTF-8, but a key "
                f"has {size} bytes: {key[:50]!r}..."
            )
            raise ValueError(msg)
        if chr(0) in key:
            msg = f"A key of PostgresStore cannot contain a NUL character: {key!r}"
            raise ValueError(msg)


def _value_column_type(codec: Codec) -> str:
    r"""Return the type of the value column for a codec.

    Args:
        codec: The codec of the store.

    Returns:
        ``"JSONB"`` for a codec named ``"json"``, else ``"BYTEA"`` for a
        binary codec and ``"TEXT"`` for a text codec.
    """
    if codec.name == "json":
        return "JSONB"
    return "BYTEA" if codec.binary else "TEXT"


def _validate_text(payload: Payload) -> Payload:
    r"""Check that a ``TEXT`` column can keep a payload.

    Args:
        payload: The payload of a text codec.

    Returns:
        The payload.

    Raises:
        ValueError: If the payload contains a NUL character.
    """
    if isinstance(payload, str) and chr(0) in payload:
        msg = "PostgresStore cannot keep a NUL character in the payload of a text codec"
        raise ValueError(msg)
    return payload


def _to_jsonb(payload: Payload) -> str:
    r"""Adapt a JSON document to a ``JSONB`` column.

    ``JSONB`` keeps a number as a decimal, and writes it back without an
    exponent: a large float such as ``1e+22`` would be read back as an
    integer. Such a number is therefore written in full, with a decimal
    point.

    Args:
        payload: A JSON document, as a ``str`` or as UTF-8 ``bytes``.

    Returns:
        The document to write.

    Raises:
        ValueError: If a string of the document contains a NUL character.
    """
    if isinstance(payload, bytes):
        payload = payload.decode()
    # The fast tests first: most documents need no change.
    if chr(92) in payload and _NUL_ESCAPE in payload and _JSON_NUL.search(payload):
        msg = "PostgresStore cannot keep a NUL character in a string of a value with a JSON codec"
        raise ValueError(msg)
    # A single character is found much faster than two.
    if "+" in payload and "e+" in payload:
        payload = _JSON_STRING_OR_LARGE_NUMBER.sub(_expand_number, payload)
    return payload


def _expand_number(match: re.Match[str]) -> str:
    r"""Write a number of a JSON document without an exponent.

    Args:
        match: A match of a string, or of a number with an exponent.

    Returns:
        The string unchanged, or the number written in full with a decimal
        point.
    """
    string, number = match.groups()
    if string is not None:
        return string
    return f"{Decimal(number):f}.0"


def _parse_location(conninfo: str, kwargs: Mapping[str, Any]) -> tuple[str, str, str] | None:
    r"""Read the host, the port and the database of a connection.

    Args:
        conninfo: A connection string or URI.
        kwargs: The keyword arguments of the connection, which take
            precedence over the string.

    Returns:
        The host, the port and the database name, each possibly empty, or
        ``None`` if the string cannot be read, or if it seems to contain
        credentials that are not percent-encoded.
    """
    try:
        params: dict[str, Any] = dict(psycopg.conninfo.conninfo_to_dict(conninfo))
    except psycopg.ProgrammingError:
        return None
    names = ("host", "port", "dbname")
    params.update({name: kwargs[name] for name in names if name in kwargs})
    host, port, dbname = (str(params.get(name) or "") for name in names)
    # An "@" inside the host (a leading one names a Unix socket) or in the
    # path of a URI, or a port that is not a number, means that a password is
    # not percent-encoded.
    _, _, location = conninfo.partition("://")
    path = location.partition("/")[2].partition("?")[0]
    if "@" in host[1:] or "@" in path or not re.fullmatch(r"[0-9,]*", port):
        return None
    return host, port, dbname


def _validate_conninfo(conninfo: str) -> None:
    r"""Check that a connection string can be read and gives a plausible
    location.

    The errors of the client library for a malformed string can quote the
    password, which this error does not.

    Args:
        conninfo: A connection string or URI.

    Raises:
        ValueError: If ``conninfo`` cannot be read, or if its host or its
            port looks like a part of the credentials.
    """
    if _parse_location(conninfo, {}) is None:
        msg = (
            "Invalid PostgreSQL connection string: it cannot be read. In a URI, "
            "percent-encode the special characters of the username and of the password; in "
            "a keyword/value string, quote the values that contain spaces"
        )
        raise ValueError(msg)


def _redact_conninfo(conninfo: str, kwargs: Mapping[str, Any]) -> str:
    r"""Return the location of a connection, without its credentials.

    Only the host, the port and the database name are kept.

    Args:
        conninfo: A connection string or URI.
        kwargs: The keyword arguments of the connection.

    Returns:
        The location as a ``postgresql://`` URI, or a placeholder if it
        cannot be read safely.

    Example:
        ```pycon
        >>> from persista.store.postgres import _redact_conninfo
        >>> _redact_conninfo("postgresql://user:secret@localhost:5432/db", {})
        'postgresql://localhost:5432/db'

        ```
    """
    location = _parse_location(conninfo, kwargs)
    # A database name that is itself a connection string can contain a
    # password.
    if location is None or any(text in location[2] for text in ("=", "://", "@")):
        return "<hidden PostgreSQL conninfo>"
    host, port, dbname = location
    netloc = f"{host}:{port}" if port else host
    return f"postgresql://{netloc}/{dbname}"


def _conninfo_to_uri(conninfo: str) -> str:
    r"""Turn a keyword/value connection string into a URI.

    Args:
        conninfo: A connection string such as ``"dbname=foo host=bar"``.

    Returns:
        The equivalent ``postgresql://`` URI, with the special characters
        percent-encoded.

    Example:
        ```pycon
        >>> from persista.store.postgres import _conninfo_to_uri
        >>> _conninfo_to_uri("host=localhost dbname=db user=ann password=p@ss")
        'postgresql://ann:p%40ss@localhost/db'

        ```
    """
    params = {
        name: str(value) for name, value in psycopg.conninfo.conninfo_to_dict(conninfo).items()
    }
    user = params.pop("user", None)
    password = params.pop("password", None)
    host = params.pop("host", "")
    port = params.pop("port", "")
    dbname = params.pop("dbname", "")
    netloc = ""
    if "," in host or "," in port:
        # The hosts and ports of several servers cannot be written in the
        # location of a URI.
        params |= {name: value for name, value in (("host", host), ("port", port)) if value}
    else:
        # A colon is part of an IPv6 address, written between brackets.
        netloc = f"[{host}]" if ":" in host else quote(host, safe="")
        if port:
            netloc = f"{netloc}:{port}"
    if user or password:
        auth = quote(user or "", safe="")
        if password:
            auth = f"{auth}:{quote(password, safe='')}"
        netloc = f"{auth}@{netloc}"
    query = urlencode(params, quote_via=quote)
    uri = f"postgresql://{netloc}/{quote(dbname, safe='')}"
    return f"{uri}?{query}" if query else uri
