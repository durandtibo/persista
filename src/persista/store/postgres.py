r"""Provide a PostgreSQL-backed implementation of ``BaseStore``."""

from __future__ import annotations

__all__ = ["MAX_KEY_BYTES", "PostgresStore"]

import contextlib
import logging
import re
import secrets
import time
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote, urlencode

from coola.display import MultilineDisplayMixin

from persista.store.sql import SQLStore
from persista.store.validation import validate_field_name
from persista.utils.imports import check_psycopg, is_psycopg_available

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
    from typing import LiteralString, Self

    from persista.store.codec import Codec
    from persista.store.types import Payload, Plan


if TYPE_CHECKING or is_psycopg_available():
    import psycopg
    import psycopg.conninfo
else:  # pragma: no cover
    from persista.utils.fallback.psycopg import psycopg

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


class PostgresStore(SQLStore, MultilineDisplayMixin):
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

    The store uses one connection, protected by the lock of the instance,
    which is replaced if it is found closed (e.g. after a network error):
    the call that finds the error fails, and the next one connects again.
    The async methods run the sync path in the worker thread of the store.
    Cancelling an async call does not stop its statement: set a
    ``statement_timeout`` to limit it.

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
        **kwargs: Additional keyword arguments of ``psycopg.connect``, such as ``connect_timeout``.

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

    _key_type = "TEXT"
    _marker = "%s"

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
        if len(table) > _MAX_TABLE_NAME_LENGTH:
            msg = (
                f"Invalid table name: {table!r}. PostgreSQL keeps at most "
                f"{_MAX_TABLE_NAME_LENGTH} characters"
            )
            raise ValueError(msg)
        super().__init__(conninfo, codec=codec, read_only=read_only, table=table, **kwargs)
        self._conninfo = conninfo
        # The name of the table, as a SQL identifier.
        self._regclass = f'"{table}"'
        self._conn: psycopg.Connection | None = None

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
        return super()._get_many(keys)

    def _contains_many(self, keys: list[str]) -> set[str]:
        _validate_keys(keys)
        return super()._contains_many(keys)

    def _put_many(self, items: dict[str, Payload]) -> None:
        _validate_keys(list(items))
        # One statement, which is atomic.
        self._run_until_no_conflict(lambda: self._upsert_rows(items))
        logger.debug("Added/replaced %d key-value pair(s)", len(items))

    def _update(self, keys: list[str], plan: Plan) -> None:
        _validate_keys(keys)
        update = super()._update
        self._run_until_no_conflict(lambda: update(keys, plan))

    def _delete_many(self, keys: list[str]) -> None:
        _validate_keys(keys)
        delete = super()._delete_many
        # Sorted, so that two writers lock the rows in the same order.
        self._run_until_no_conflict(lambda: delete(sorted(keys)))

    def _clear(self) -> None:
        self._run_until_no_conflict(super()._clear)

    ##########################
    #     Backend access     #
    ##########################

    def _fetch(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        return self.connection.execute(cast("LiteralString", sql), params or None).fetchall()

    def _execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        self.connection.execute(cast("LiteralString", sql), params or None)

    def _executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> None:
        with self.connection.cursor() as cursor:
            cursor.executemany(cast("LiteralString", sql), rows)

    def _fetch_batches(
        self, sql: str, params: Sequence[Any], batch_size: int
    ) -> Iterator[list[tuple[Any, ...]]]:
        connection = self.connection
        # A server-side cursor only exists in a transaction.
        with connection.transaction(), connection.cursor(name=_FILTER_CURSOR) as cursor:
            cursor.execute(cast("LiteralString", sql), params or None)
            while rows := cursor.fetchmany(batch_size):
                yield rows

    @contextlib.contextmanager
    def _transaction(self) -> Generator[None, None, None]:
        connection = self.connection
        with connection.transaction():
            connection.execute(_SET_REPEATABLE_READ)
            yield

    ###########################
    #     Template helpers    #
    ###########################

    def _value_type(self) -> str:
        return _value_column_type(self._codec)

    def _value_expression(self) -> str:
        # JSONB is read as text, which the codec decodes.
        return "value::text" if self._value_type() == "JSONB" else "value"

    def _key_condition(self, keys: list[str]) -> tuple[str, list[Any]]:
        # One array parameter, whatever the number of keys.
        return "key = ANY(%s)", [keys]

    def _create_table(self) -> None:
        # Two sessions that create the same table at the same time can
        # fail, even with IF NOT EXISTS: make them wait for each other.
        with self.connection.transaction():
            self.connection.execute(
                "SELECT pg_advisory_xact_lock(%s, hashtext(%s))",
                (_CREATE_LOCK_SPACE, self._table),
            )
            super()._create_table()

    def _table_columns(self) -> list[tuple[str, str, bool]]:
        # The table is the one that the queries of the store use, which
        # depends on the search path.
        columns = self._fetch(
            "SELECT a.attname::text, format_type(a.atttypid, a.atttypmod), "
            "COALESCE(a.attnum = ANY(i.indkey), FALSE) "
            "FROM pg_attribute AS a "
            "LEFT JOIN pg_index AS i ON i.indrelid = a.attrelid AND i.indisprimary "
            "WHERE a.attrelid = to_regclass(%s) AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY a.attnum",
            (self._regclass,),
        )
        return [(name, dtype, primary) for name, dtype, primary in columns]

    def _upsert_rows(self, items: Mapping[str, Payload]) -> None:
        keys, values = self._rows(items)
        if len(keys) == 1:
            self._execute(self._upsert_one, (keys[0], values[0]))
            return
        # One statement for every row, much faster than executemany.
        self._execute(
            self._unnest_query(
                "INSERT INTO {table} (key, value) "
                "SELECT rows.key, rows.value::{value_type} FROM {rows} "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value"
            ),
            (keys, values),
        )

    def _update_rows(self, items: Mapping[str, Payload]) -> None:
        keys, values = self._rows(items)
        self._execute(
            self._unnest_query(
                "UPDATE {table} AS target SET value = rows.value::{value_type} "
                "FROM {rows} WHERE target.key = rows.key"
            ),
            (keys, values),
        )

    def _unnest_query(self, template: str) -> str:
        r"""Build a statement that writes the rows of two arrays.

        Args:
            template: The statement, with the placeholders of ``_query``
                and ``{rows}``: a ``FROM`` item named ``rows``, with the
                columns ``key`` and ``value``, which takes two parameters.

        Returns:
            The statement.
        """
        array = "bytea[]" if self._value_type() == "BYTEA" else "text[]"
        rows = f"unnest(%b::text[], %b::{array}) AS rows (key, value)"
        # {rows} is replaced first: it has no placeholder of its own.
        return self._query(template.replace("{rows}", rows))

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
        value_type = self._value_type()
        if value_type == "JSONB":
            values = map(_to_jsonb, values)
        elif value_type == "TEXT":
            values = map(_validate_text, values)
        return keys, list(values)

    def _safe_database(self) -> str:
        return _redact_conninfo(self._conninfo, self._kwargs)

    def _is_conflict(self, error: BaseException) -> bool:
        r"""Indicate whether an error is a conflict with another
        transaction, which running again solves.

        Args:
            error: The error of a statement.

        Returns:
            ``True`` for a serialization failure or a deadlock.
        """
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
