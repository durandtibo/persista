r"""Unit tests of :class:`~persista.store.PostgresStore`.

They replace the connections by mocks, so they check what the store asks
the database to do. What a real server does with it is tested in
``tests/integration/store/``.
"""

from __future__ import annotations

import logging
import traceback
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from persista.store import JsonCodec, PickleCodec, PostgresStore
from persista.store.plan import build_plan
from persista.store.postgres import (
    _JSON_STRING_OR_LARGE_NUMBER,
    MAX_KEY_BYTES,
    _conninfo_to_uri,
    _expand_number,
    _parse_location,
    _redact_conninfo,
    _retry_delay,
    _to_jsonb,
    _validate_conninfo,
    _validate_keys,
    _validate_text,
    _value_column_type,
)
from persista.testing.fixtures import psycopg_available, psycopg_not_available
from persista.utils.imports import is_psycopg_available

if is_psycopg_available():
    import psycopg

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

MODULE = "persista.store.postgres"

URL = "postgresql://localhost:5432/db"

SURROGATE = chr(0xD800)
NUL = chr(0)
BACKSLASH = chr(92)
# How a JSON document writes a NUL character in a string.
NUL_ESCAPE = BACKSLASH + "u0000"

HIDDEN = "<hidden PostgreSQL conninfo>"

JSON_COLUMNS = [("key", "text", True), ("value", "jsonb", False)]
PICKLE_COLUMNS = [("key", "text", True), ("value", "bytea", False)]

# Every primitive that takes keys.
KEY_PRIMITIVES = [
    pytest.param(lambda s, k: s._get_many(["a", k]), id="get_many"),
    pytest.param(lambda s, k: s._contains_many(["a", k]), id="contains_many"),
    pytest.param(lambda s, k: s._put_many({"a": "{}", k: "{}"}), id="put_many"),
    pytest.param(lambda s, k: s._update(["a", k], MagicMock()), id="update"),
    pytest.param(lambda s, k: s._delete_many(["a", k]), id="delete_many"),
]


def text(query: Any) -> str:
    r"""Return the SQL of a query."""
    return query if isinstance(query, str) else query.as_string(None)


def cursor(rows: list[Any]) -> MagicMock:
    r"""Return a cursor that reads some rows."""
    result = MagicMock()
    result.fetchall.return_value = rows
    return result


def acursor(rows: list[Any]) -> MagicMock:
    r"""Return an async cursor that reads some rows."""
    result = MagicMock()
    result.fetchall = AsyncMock(return_value=rows)
    return result


def server_cursor(connection: MagicMock, rows: list[Any]) -> MagicMock:
    r"""Make the server-side cursor of a mock connection read some rows,
    and return it."""
    result = connection.cursor.return_value.__enter__.return_value
    result.fetchmany.side_effect = [rows, []]
    return result


def aserver_cursor(connection: MagicMock, rows: list[Any]) -> MagicMock:
    r"""Make the server-side cursor of a mock async connection read some
    rows, and return it."""
    result = connection.cursor.return_value.__aenter__.return_value
    result.execute = AsyncMock()
    result.fetchmany = AsyncMock(side_effect=[rows, []])
    return result


def sync_connection(columns: list[Any] | None = None) -> MagicMock:
    r"""Return a mock connection to a database that has the table."""
    connection = MagicMock()
    connection.closed = False
    connection.execute.return_value = cursor(columns or JSON_COLUMNS)
    return connection


def statements(connection: MagicMock) -> list[str]:
    r"""Return the SQL of the statements run on a mock connection."""
    return [text(call.args[0]) for call in connection.execute.call_args_list]


@pytest.fixture
def connection(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    r"""Replace the sync connection by a mock, and return it."""
    connection = sync_connection()
    monkeypatch.setattr(f"{MODULE}.psycopg.connect", MagicMock(return_value=connection))
    return connection


@pytest.fixture
def store(connection: MagicMock) -> Generator[PostgresStore, None, None]:
    with PostgresStore(URL) as store:
        connection.reset_mock()
        yield store


###################################
#     Tests for PostgresStore     #
###################################


# --- constructor ---


@psycopg_not_available
def test_init_without_psycopg() -> None:
    with pytest.raises(RuntimeError, match=r"'psycopg' package is required"):
        PostgresStore(URL)


@psycopg_available
def test_init_does_not_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    connect = MagicMock()
    monkeypatch.setattr(f"{MODULE}.psycopg.connect", connect)
    assert (PostgresStore(URL).closed, connect.call_count) == (True, 0)


@psycopg_available
def test_init_default_codec() -> None:
    assert isinstance(PostgresStore(URL)._codec, JsonCodec)


@psycopg_available
@pytest.mark.parametrize("table", ["", "1a", "a-b", 'a"b', "a; DROP TABLE b"])
def test_init_invalid_table_name(table: str) -> None:
    with pytest.raises(ValueError, match=r"Invalid table name"):
        PostgresStore(URL, table=table)


@psycopg_available
def test_init_longest_table_name() -> None:
    assert PostgresStore(URL, table="a" * 63)._table == "a" * 63


@psycopg_available
def test_init_too_long_table_name() -> None:
    with pytest.raises(ValueError, match=r"at most 63 characters"):
        PostgresStore(URL, table="a" * 64)


@psycopg_available
def test_init_unsupported_codec() -> None:
    codec = MagicMock(binary=False)
    codec.name = "Yaml"
    with pytest.raises(ValueError, match=r"Invalid codec name"):
        PostgresStore(URL, codec=codec)


@psycopg_available
def test_init_codec_and_table_are_keyword_only() -> None:
    with pytest.raises(TypeError, match=r"positional argument"):
        PostgresStore(URL, "documents")


# --- connection ---


@psycopg_available
def test_connection(store: PostgresStore, connection: MagicMock) -> None:
    assert store.connection is connection


@psycopg_available
def test_connection_closed_store() -> None:
    with pytest.raises(RuntimeError, match=r"PostgresStore is not open"):
        _ = PostgresStore(URL).connection


# --- URI ---


@psycopg_available
@pytest.mark.parametrize("scheme", ["postgresql", "postgres"])
def test_to_uri_keeps_a_uri(scheme: str) -> None:
    uri = f"{scheme}://user:secret@localhost/db?sslmode=require"
    assert PostgresStore(uri, table="t", codec=PickleCodec()).to_uri() == uri


@psycopg_available
def test_to_uri_converts_a_connection_string() -> None:
    store = PostgresStore("host=localhost port=5433 dbname=db user=ann")
    assert store.to_uri() == "postgresql://ann@localhost:5433/db"


@psycopg_available
def test_from_uri_read_only() -> None:
    assert PostgresStore.from_uri(URL, read_only=True).read_only


@psycopg_available
def test_from_uri() -> None:
    store = PostgresStore.from_uri(URL)
    assert (store.to_uri(), store.closed) == (URL, True)


@psycopg_available
def test_from_uri_passes_the_arguments() -> None:
    codec = PickleCodec()
    store = PostgresStore.from_uri(URL, codec=codec, table="t", connect_timeout=3)
    assert (store._codec, store._table, store._kwargs) == (codec, "t", {"connect_timeout": 3})


# --- _open ---


@psycopg_available
def test__open_connects(monkeypatch: pytest.MonkeyPatch) -> None:
    connect = MagicMock(return_value=sync_connection())
    monkeypatch.setattr(f"{MODULE}.psycopg.connect", connect)
    PostgresStore(URL, connect_timeout=3).open()
    connect.assert_called_once_with(URL, autocommit=True, connect_timeout=3)


@psycopg_available
def test__rows_of_a_text_codec_with_nul() -> None:
    codec = MagicMock(binary=False)
    codec.name = "text"
    store = PostgresStore(URL, codec=codec)
    with pytest.raises(ValueError, match=r"cannot keep a NUL character"):
        store._rows({"a": f"x{chr(0)}"})


@psycopg_available
def test__open_uses_read_committed(connection: MagicMock) -> None:
    with PostgresStore(URL):
        assert (connection.isolation_level, statements(connection)[0]) == (
            psycopg.IsolationLevel.READ_COMMITTED,
            "SET default_transaction_isolation = 'read committed'",
        )


@psycopg_available
def test__open_invalid_conninfo_does_not_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    connect = MagicMock()
    monkeypatch.setattr(f"{MODULE}.psycopg.connect", connect)
    with pytest.raises(ValueError, match=r"Invalid PostgreSQL connection string"):
        PostgresStore("host=localhost password=a b").open()
    assert connect.call_count == 0


@psycopg_available
def test__open_failure_closes_the_connection(connection: MagicMock) -> None:
    connection.execute.return_value = cursor(PICKLE_COLUMNS)
    store = PostgresStore(URL)
    with pytest.raises(ValueError, match=r"does not match the codec"):
        store.open()
    assert (store.closed, connection.close.call_count, store._conn) == (True, 1, None)


# --- _close ---


@psycopg_available
def test__close(store: PostgresStore, connection: MagicMock) -> None:
    store._close()
    assert (connection.close.call_count, store._conn) == (1, None)


@psycopg_available
def test__close_without_connection(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=MODULE):
        PostgresStore(URL)._close()
    assert caplog.messages == []


@psycopg_available
def test__close_logs_no_password(connection: MagicMock, caplog: pytest.LogCaptureFixture) -> None:
    del connection
    with caplog.at_level(logging.DEBUG), PostgresStore("postgresql://u:s3cret@localhost/db"):
        pass
    assert "s3cret" not in caplog.text


# --- reads ---


@psycopg_available
def test__get_many_one_key(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([("a", "{}")])
    assert store._get_many(["a"]) == {"a": "{}"}
    query, params = connection.execute.call_args.args
    assert (text(query), params) == (
        'SELECT key, value::text FROM "store" WHERE key = %s',
        ["a"],
    )


@psycopg_available
def test__get_many_several_keys(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([("a", "{}")])
    assert store._get_many(["a", "b"]) == {"a": "{}"}
    query, params = connection.execute.call_args.args
    assert (text(query), params) == (
        'SELECT key, value::text FROM "store" WHERE key = ANY(%s)',
        [["a", "b"]],
    )


@psycopg_available
def test__contains_many(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([("b",)])
    assert store._contains_many(["a", "b"]) == {"b"}


@psycopg_available
def test__count(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([(3,)])
    assert store._count() == 3


@psycopg_available
@pytest.mark.parametrize("key", [NUL, SURROGATE, "a" * (MAX_KEY_BYTES + 1)])
@pytest.mark.parametrize("operation", KEY_PRIMITIVES)
def test_rejected_key_runs_no_statement(
    store: PostgresStore,
    connection: MagicMock,
    operation: Callable[[PostgresStore, str], Any],
    key: str,
) -> None:
    with pytest.raises(ValueError, match=r"A key of PostgresStore"):
        operation(store, key)
    assert connection.mock_calls == []


# --- writes ---


@psycopg_available
def test__put_many_runs_one_statement(store: PostgresStore, connection: MagicMock) -> None:
    store._put_many({"a": "{}"})
    assert (connection.execute.call_count, connection.transaction.call_count) == (1, 0)


@psycopg_available
def test__put_many_upserts_the_pair(store: PostgresStore, connection: MagicMock) -> None:
    store._put_many({"a": "{}"})
    query, params = connection.execute.call_args.args
    assert ("ON CONFLICT" in text(query), list(params)) == (True, ["a", "{}"])


@psycopg_available
def test__put_many_runs_again_after_a_deadlock(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.side_effect = [psycopg.errors.DeadlockDetected("deadlock"), MagicMock()]
    store._put_many({"a": "{}"})
    assert connection.execute.call_count == 2


@psycopg_available
def test__put_many_rejected_value(store: PostgresStore, connection: MagicMock) -> None:
    with pytest.raises(ValueError, match=r"cannot keep a NUL character"):
        store._put_many({"a": "{}", "b": f'{{"v": "{NUL_ESCAPE}"}}'})
    assert connection.mock_calls == []


@psycopg_available
def test__update_writes_the_result_of_the_plan(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([("a", '{"x": 1}')])
    store._update(["a"], build_plan({"a": '{"y": 2}'}, "merge", JsonCodec()))
    query, params = connection.execute.call_args.args
    assert (text(query).startswith("UPDATE"), params) == (True, (["a"], ['{"x": 1, "y": 2}']))


@psycopg_available
def test__update_reads_at_repeatable_read(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([])
    store._update(["a"], lambda _existing: {})
    assert statements(connection) == [
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ",
        'SELECT key, value::text FROM "store" WHERE key = %s',
    ]


@psycopg_available
def test__update_runs_the_plan_again_after_a_conflict(
    store: PostgresStore, connection: MagicMock
) -> None:
    connection.execute.side_effect = [
        MagicMock(),  # SET
        cursor([]),
        psycopg.errors.SerializationFailure("conflict"),  # INSERT
        MagicMock(),  # SET
        cursor([("a", "{}")]),
        MagicMock(),  # UPDATE
    ]
    connection.transaction.return_value.__exit__.return_value = False
    plan = MagicMock(return_value={"a": "{}"})
    store._update(["a"], plan)
    assert [call.args[0] for call in plan.call_args_list] == [{}, {"a": "{}"}]


@psycopg_available
def test__update_other_error_is_raised(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.side_effect = psycopg.OperationalError("server gone")
    connection.transaction.return_value.__exit__.return_value = False
    with pytest.raises(psycopg.OperationalError, match=r"server gone"):
        store._update(["a"], lambda _existing: {})


@psycopg_available
def test__update_runs_in_a_transaction(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([])
    store._update(["a"], lambda _existing: {})
    assert connection.transaction.call_count == 1


@psycopg_available
def test__update_plan_error_writes_nothing(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([("a", "{}")])
    connection.transaction.return_value.__exit__.return_value = False
    with pytest.raises(KeyError, match=r"already exist"):
        store._update(["a"], build_plan({"a": "{}"}, "raise", JsonCodec()))
    assert not any("INSERT" in statement for statement in statements(connection))


@psycopg_available
def test__delete_many(store: PostgresStore, connection: MagicMock) -> None:
    store._delete_many(["b", "a"])
    query, params = connection.execute.call_args.args
    assert (text(query), params) == ('DELETE FROM "store" WHERE key = ANY(%s)', [["a", "b"]])


@psycopg_available
def test__clear(store: PostgresStore, connection: MagicMock) -> None:
    store._clear()
    assert statements(connection) == ['DELETE FROM "store"']


# --- iteration ---


@psycopg_available
def test__iter_batches_uses_the_last_key(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.side_effect = [cursor([("a", "1"), ("b", "2")]), cursor([("c", "3")])]
    assert list(store._iter_batches(2)) == [{"a": "1", "b": "2"}, {"c": "3"}]
    assert [call.args[1] for call in connection.execute.call_args_list] == [[2], ["b", 2]]


@psycopg_available
def test__iter_batches_full_last_batch(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.side_effect = [cursor([("a", "1")]), cursor([])]
    assert list(store._iter_batches(1)) == [{"a": "1"}]


@psycopg_available
def test__iter_batches_empty(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([])
    assert list(store._iter_batches(2)) == []


@psycopg_available
def test__iter_key_batches(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.side_effect = [cursor([("a",), ("b",)]), cursor([("c",)])]
    assert list(store._iter_key_batches(2)) == [["a", "b"], ["c"]]
    assert [call.args[1] for call in connection.execute.call_args_list] == [[2], ["b", 2]]


@psycopg_available
def test__iter_key_batches_empty(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([])
    assert list(store._iter_key_batches(2)) == []


# --- filter ---


@psycopg_available
def test__iter_candidates_json(store: PostgresStore, connection: MagicMock) -> None:
    server = server_cursor(connection, [("a", "{}")])
    assert list(store._iter_candidates({"author": "Alice"})) == [{"a": "{}"}]
    query, params = server.execute.call_args.args
    assert (text(query), params) == (
        "SELECT key, value::text FROM \"store\" WHERE value->>'author' = %s::text",
        ["Alice"],
    )


@psycopg_available
def test__iter_candidates_uses_a_server_side_cursor(
    store: PostgresStore, connection: MagicMock
) -> None:
    server_cursor(connection, [])
    list(store._iter_candidates({}))
    connection.cursor.assert_called_once_with(name="persista_filter")


@psycopg_available
def test__iter_candidates_no_match(store: PostgresStore, connection: MagicMock) -> None:
    server_cursor(connection, [])
    assert list(store._iter_candidates({"a": 1})) == []


@psycopg_available
def test__iter_candidates_pickle(connection: MagicMock) -> None:
    connection.execute.return_value = cursor(PICKLE_COLUMNS)
    with PostgresStore(URL, codec=PickleCodec()) as store:
        server = server_cursor(connection, [("a", b"x")])
        assert list(store._iter_candidates({"author": "Alice"})) == [{"a": b"x"}]
        assert "WHERE" not in text(server.execute.call_args.args[0])


@psycopg_available
def test__filter_condition_str() -> None:
    assert PostgresStore(URL)._filter_condition("author", "Alice") == (
        "value->>'author' = %s::text",
        ["Alice"],
    )


@psycopg_available
def test__filter_condition_int() -> None:
    assert PostgresStore(URL)._filter_condition("year", -7) == (
        "value @> %s::jsonb",
        ['{"year": -7}'],
    )


@psycopg_available
@pytest.mark.parametrize("field", ["a'; DROP TABLE store; --", "a b", "a%s", "a\n"])
def test__filter_condition_invalid_field(field: str) -> None:
    with pytest.raises(ValueError, match=r"Invalid filter field name"):
        PostgresStore(URL)._filter_condition(field, "x")


@psycopg_available
@pytest.mark.parametrize(
    "fields", [{}, {"a": None, "b": True, "c": 1.5, "d": [1], "e-f": "x", "g": 2**53}]
)
def test__iter_candidates_without_condition(
    store: PostgresStore, connection: MagicMock, fields: dict[str, Any]
) -> None:
    server = server_cursor(connection, [])
    list(store._iter_candidates(fields))
    assert server.execute.call_args.args == ('SELECT key, value::text FROM "store"', None)


@psycopg_available
def test__iter_candidates_several_conditions(store: PostgresStore, connection: MagicMock) -> None:
    server = server_cursor(connection, [])
    list(store._iter_candidates({"a": "x", "b": None, "c": 1}))
    expected = (
        "SELECT key, value::text FROM \"store\" WHERE value->>'a' = %s::text AND value @> %s::jsonb"
    )
    assert server.execute.call_args.args == (expected, ["x", '{"c": 1}'])


# --- async primitives ---


# --- lifecycle of the async connections ---


###########################################
#     Tests for the template helpers      #
###########################################


@psycopg_available
def test__value_type() -> None:
    assert PostgresStore(URL, codec=PickleCodec())._value_type() == "BYTEA"


@psycopg_available
@pytest.mark.parametrize(
    ("codec", "expected"), [(JsonCodec(), "value::text"), (PickleCodec(), "value")]
)
def test__value_expression(codec: Any, expected: str) -> None:
    assert PostgresStore(URL, codec=codec)._value_expression() == expected


@psycopg_available
def test__key_condition() -> None:
    assert PostgresStore(URL)._key_condition(["a", "b"]) == ("key = ANY(%s)", [["a", "b"]])


@psycopg_available
def test__safe_database() -> None:
    assert PostgresStore("postgresql://u:s3cret@localhost/db")._safe_database() == (
        "postgresql://localhost/db"
    )


@psycopg_available
@pytest.mark.parametrize(("codec", "array"), [(JsonCodec(), "text[]"), (PickleCodec(), "bytea[]")])
def test__unnest_query(codec: Any, array: str) -> None:
    store = PostgresStore(URL, codec=codec, table="Docs")
    assert store._unnest_query("{table} {rows} {value_type}").startswith(
        f'"Docs" unnest(%b::text[], %b::{array}) AS rows (key, value) '
    )


# --- schema ---


@psycopg_available
def test__init_schema_existing_table(store: PostgresStore, connection: MagicMock) -> None:
    store._init_schema()
    assert (len(statements(connection)), connection.transaction.call_count) == (1, 0)


@psycopg_available
@pytest.mark.parametrize(
    ("codec", "columns", "value_type"),
    [
        pytest.param(JsonCodec(), JSON_COLUMNS, "JSONB", id="json"),
        pytest.param(PickleCodec(), PICKLE_COLUMNS, "BYTEA", id="pickle"),
    ],
)
def test__init_schema_creates_the_table(
    connection: MagicMock, codec: Any, columns: list[Any], value_type: str
) -> None:
    connection.execute.side_effect = [
        cursor([]),  # SET
        cursor([]),  # The table does not exist.
        cursor([]),  # The lock.
        cursor([]),  # CREATE TABLE
        cursor(columns),
    ]
    with PostgresStore(URL, codec=codec):
        assert statements(connection)[3] == (
            'CREATE TABLE IF NOT EXISTS "store" '
            f"(key TEXT PRIMARY KEY, value {value_type} NOT NULL)"
        )


@psycopg_available
def test__init_schema_mismatch_hides_the_password(connection: MagicMock) -> None:
    connection.execute.return_value = cursor([("key", "text", True)])
    with pytest.raises(ValueError, match=r"does not match the codec") as info:
        PostgresStore("postgresql://u:s3cret@localhost/db").open()
    assert "s3cret" not in str(info.value)


@psycopg_available
def test__table_columns(store: PostgresStore, connection: MagicMock) -> None:
    assert store._table_columns() == JSON_COLUMNS
    assert connection.execute.call_args.args[1] == ('"store"',)


# --- statements ---


@psycopg_available
def test__fetch(store: PostgresStore, connection: MagicMock) -> None:
    connection.execute.return_value = cursor([(1,)])
    assert store._fetch("SELECT 1", ("a",)) == [(1,)]
    connection.execute.assert_called_once_with("SELECT 1", ("a",))


@psycopg_available
def test__execute(store: PostgresStore, connection: MagicMock) -> None:
    store._execute("DELETE 1", ["a"])
    connection.execute.assert_called_once_with("DELETE 1", ["a"])


@psycopg_available
def test__execute_without_parameters(store: PostgresStore, connection: MagicMock) -> None:
    store._execute("DELETE 1")
    connection.execute.assert_called_once_with("DELETE 1", None)


@psycopg_available
def test__executemany(store: PostgresStore, connection: MagicMock) -> None:
    store._executemany("INSERT 1", [("a",), ("b",)])
    server = connection.cursor.return_value.__enter__.return_value
    server.executemany.assert_called_once_with("INSERT 1", [("a",), ("b",)])


@psycopg_available
def test__fetch_batches(store: PostgresStore, connection: MagicMock) -> None:
    server_cursor(connection, [("a",)])
    assert list(store._fetch_batches("SELECT 1", [], 2)) == [[("a",)]]


@psycopg_available
def test__transaction(store: PostgresStore, connection: MagicMock) -> None:
    with store._transaction():
        pass
    assert (statements(connection), connection.transaction.call_count) == (
        ["SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"],
        1,
    )


@psycopg_available
def test__create_table_takes_an_advisory_lock(store: PostgresStore, connection: MagicMock) -> None:
    store._create_table()
    assert [statement.split()[1].split("(")[0] for statement in statements(connection)] == [
        "pg_advisory_xact_lock",
        "TABLE",
    ]


@psycopg_available
def test__rows_sorts_the_keys() -> None:
    assert PostgresStore(URL)._rows({"b": b"{}", "a": '{"x": 1e+22}'}) == (
        ["a", "b"],
        ['{"x": 10000000000000000000000.0}', "{}"],
    )


@psycopg_available
def test__rows_pickle_keeps_the_bytes() -> None:
    payload = NUL_ESCAPE.encode() + b"e+\xff"
    assert PostgresStore(URL, codec=PickleCodec())._rows({"a": payload}) == (["a"], [payload])


@psycopg_available
def test__rows_does_not_modify_the_items() -> None:
    items = {"a": '{"x": 1e+22}'}
    PostgresStore(URL)._rows(items)
    assert items == {"a": '{"x": 1e+22}'}


@psycopg_available
def test__upsert_rows_one_pair(store: PostgresStore, connection: MagicMock) -> None:
    store._upsert_rows({"a": "{}"})
    connection.execute.assert_called_once_with(
        'INSERT INTO "store" (key, value) VALUES (%s, %s) '
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        ("a", "{}"),
    )


@psycopg_available
def test__upsert_rows_several_pairs(store: PostgresStore, connection: MagicMock) -> None:
    store._upsert_rows({"b": "{}", "a": "{}"})
    connection.execute.assert_called_once_with(
        'INSERT INTO "store" (key, value) '
        "SELECT rows.key, rows.value::JSONB FROM "
        "unnest(%b::text[], %b::text[]) AS rows (key, value) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (["a", "b"], ["{}", "{}"]),
    )


@psycopg_available
def test__update_rows(store: PostgresStore, connection: MagicMock) -> None:
    store._update_rows({"b": "{}", "a": "{}"})
    connection.execute.assert_called_once_with(
        'UPDATE "store" AS target SET value = rows.value::JSONB '
        "FROM unnest(%b::text[], %b::text[]) AS rows (key, value) WHERE target.key = rows.key",
        (["a", "b"], ["{}", "{}"]),
    )


# --- conflicts ---


@psycopg_available
@pytest.mark.parametrize("name", ["SerializationFailure", "DeadlockDetected"])
def test__is_conflict(name: str) -> None:
    assert PostgresStore(URL)._is_conflict(getattr(psycopg.errors, name)("conflict"))


@psycopg_available
def test__is_conflict_other_error() -> None:
    assert not PostgresStore(URL)._is_conflict(psycopg.OperationalError("server gone"))


@psycopg_available
def test__run_until_no_conflict_runs_again(store: PostgresStore) -> None:
    operation = MagicMock(side_effect=[psycopg.errors.DeadlockDetected("deadlock"), None])
    store._run_until_no_conflict(operation)
    assert operation.call_count == 2


@psycopg_available
def test__run_until_no_conflict_other_error(store: PostgresStore) -> None:
    operation = MagicMock(side_effect=psycopg.OperationalError("server gone"))
    with pytest.raises(psycopg.OperationalError, match=r"server gone"):
        store._run_until_no_conflict(operation)


# --- connections ---


@psycopg_available
def test__connect(connection: MagicMock) -> None:
    assert PostgresStore(URL)._connect() is connection


@psycopg_available
def test__connect_failure_closes_the_connection(connection: MagicMock) -> None:
    connection.execute.side_effect = psycopg.OperationalError("server gone")
    with pytest.raises(psycopg.OperationalError, match=r"server gone"):
        PostgresStore(URL)._connect()
    connection.close.assert_called_once_with()


@psycopg_available
def test_connection_closed_is_replaced(
    store: PostgresStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = store.connection
    old.closed = True
    new = sync_connection()
    monkeypatch.setattr(f"{MODULE}.psycopg.connect", MagicMock(return_value=new))
    assert store.connection is new


# --- repr ---


@psycopg_available
@pytest.mark.parametrize("operation", [repr, str])
@pytest.mark.parametrize(
    "conninfo",
    [
        "postgresql://admin:s3cret@localhost/db",
        "postgresql://localhost/db?user=admin&password=s3cret",
        "host=localhost user=admin password=s3cret",
        "postgresql://admin:s3@cret@localhost/db",
        "postgresql://admin:s3cret/x@localhost/db",
        "host=localhost password=a s3cret",
    ],
)
def test_repr_hides_the_credentials(operation: Callable[[Any], str], conninfo: str) -> None:
    secrets = ["s3cret"]
    result = operation(PostgresStore(conninfo, password=secrets[0]))
    assert "cret" not in result


@psycopg_available
def test_repr_runs_no_query(store: PostgresStore, connection: MagicMock) -> None:
    repr(store)
    assert connection.mock_calls == []


@psycopg_available
def test__display_fields() -> None:
    secrets = ["s3cret", "other"]
    store = PostgresStore(f"postgresql://u:{secrets[0]}@localhost/db", password=secrets[1])
    assert store._display_fields() == {
        "conninfo": "postgresql://localhost/db",
        "table": "store",
        "closed": True,
    }


@psycopg_available
def test__display_fields_codec_and_open(connection: MagicMock) -> None:
    connection.execute.return_value = cursor(PICKLE_COLUMNS)
    codec = PickleCodec()
    with PostgresStore(URL, codec=codec, table="t") as store:
        assert store._display_fields() == {
            "conninfo": URL,
            "table": "t",
            "closed": False,
            "codec": codec,
        }


##################################
#     Tests for _retry_delay     #
##################################


@pytest.mark.parametrize(("attempt", "limit"), [(0, 0.001), (3, 0.008), (100, 0.1)])
def test__retry_delay(monkeypatch: pytest.MonkeyPatch, attempt: int, limit: float) -> None:
    monkeypatch.setattr(f"{MODULE}.secrets.randbelow", lambda bound: bound - 1)
    assert _retry_delay(attempt) == limit


def test__retry_delay_minimum(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f"{MODULE}.secrets.randbelow", lambda _bound: 0)
    assert _retry_delay(5) == 0.0


#####################################
#     Tests for _validate_keys      #
#####################################


@pytest.mark.parametrize(
    "key",
    ["", "a", "é" * (MAX_KEY_BYTES // 2), "a" * MAX_KEY_BYTES, BACKSLASH + "0", "🎉"],
)
def test__validate_keys(key: str) -> None:
    keys = [key]
    _validate_keys(keys)
    assert keys == [key]


def test__validate_keys_empty() -> None:
    keys: list[str] = []
    _validate_keys(keys)
    assert keys == []


@pytest.mark.parametrize(
    ("key", "match"),
    [
        pytest.param(NUL, r"cannot contain a NUL character", id="nul"),
        pytest.param(f"a{NUL}b", r"cannot contain a NUL character", id="inner_nul"),
        pytest.param(SURROGATE, r"lone surrogate", id="surrogate"),
        pytest.param("a" * (MAX_KEY_BYTES + 1), r"has 2693 bytes", id="too_long"),
        pytest.param("é" * (MAX_KEY_BYTES // 2 + 1), r"has 2694 bytes", id="too_long_utf8"),
    ],
)
def test__validate_keys_rejected(key: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _validate_keys(["a", key])


#################################
#     Tests for _to_jsonb       #
#################################


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param("{}", "{}", id="empty"),
        pytest.param(b'{"a": "\xc3\xa9"}', '{"a": "é"}', id="bytes"),
        pytest.param('{"a": 1e-07}', '{"a": 1e-07}', id="negative_exponent"),
        pytest.param('{"a": 1e+16}', '{"a": 10000000000000000.0}', id="large"),
        pytest.param(
            '{"a": [-1.5e+22, 2e+16]}',
            '{"a": [-15000000000000000000000.0, 20000000000000000.0]}',
            id="several",
        ),
        pytest.param('{"1e+22": "2e+22"}', '{"1e+22": "2e+22"}', id="strings"),
        pytest.param(
            f'{{"a": "{BACKSLASH}"1e+22", "b": 1e+16}}',
            f'{{"a": "{BACKSLASH}"1e+22", "b": 10000000000000000.0}}',
            id="escaped_quote",
        ),
        pytest.param(
            f'{{"a": "{BACKSLASH}{NUL_ESCAPE}"}}',
            f'{{"a": "{BACKSLASH}{NUL_ESCAPE}"}}',
            id="escaped_backslash_before_u0000",
        ),
    ],
)
def test__to_jsonb(payload: str | bytes, expected: str) -> None:
    assert _to_jsonb(payload) == expected


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(f'{{"a": "{NUL_ESCAPE}"}}', id="value"),
        pytest.param(f'{{"{NUL_ESCAPE}": 1}}', id="key"),
        pytest.param(f'{{"a": "x{BACKSLASH}{BACKSLASH}{NUL_ESCAPE}"}}', id="after_backslash"),
    ],
)
def test__to_jsonb_nul(payload: str) -> None:
    with pytest.raises(ValueError, match=r"cannot keep a NUL character"):
        _to_jsonb(payload)


#####################################
#     Tests for _expand_number      #
#####################################


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param("1e+16", "10000000000000000.0", id="integer_mantissa"),
        pytest.param("-1.25e+20", "-125000000000000000000.0", id="negative"),
        pytest.param('"1e+16"', '"1e+16"', id="string"),
    ],
)
def test__expand_number(document: str, expected: str) -> None:
    assert _expand_number(_JSON_STRING_OR_LARGE_NUMBER.fullmatch(document)) == expected


def test__expand_number_keeps_the_float() -> None:
    document = repr(1.7976931348623157e308)
    result = _expand_number(_JSON_STRING_OR_LARGE_NUMBER.fullmatch(document))
    assert float(result) == 1.7976931348623157e308


######################################
#     Tests for _parse_location      #
######################################


@psycopg_available
@pytest.mark.parametrize(
    ("conninfo", "expected"),
    [
        pytest.param(URL, ("localhost", "5432", "db"), id="uri"),
        pytest.param("host=h dbname=d", ("h", "", "d"), id="string"),
        pytest.param("", ("", "", ""), id="empty"),
        pytest.param("host=@abstract", ("@abstract", "", ""), id="abstract_socket"),
        pytest.param("host=a,b port=1,2", ("a,b", "1,2", ""), id="several_servers"),
    ],
)
def test__parse_location(conninfo: str, expected: tuple[str, str, str]) -> None:
    assert _parse_location(conninfo, {}) == expected


@psycopg_available
def test__parse_location_kwargs_take_precedence() -> None:
    kwargs = {"host": "other", "port": 1, "password": "s3cret"}
    assert _parse_location(URL, kwargs) == ("other", "1", "db")


@psycopg_available
@pytest.mark.parametrize(
    "conninfo",
    [
        pytest.param("host=h password=a b", id="unreadable"),
        pytest.param("postgresql://u:%zz@h/db", id="bad_escape"),
        pytest.param("postgresql://u:se@cret@h/db", id="at_in_password"),
        pytest.param("postgresql://u:se/cret@h/db", id="slash_in_password"),
        pytest.param("postgresql://u:12/cret@h/db", id="slash_after_digits"),
    ],
)
def test__parse_location_invalid(conninfo: str) -> None:
    assert _parse_location(conninfo, {}) is None


#########################################
#     Tests for _validate_conninfo      #
#########################################


@psycopg_available
def test__validate_conninfo() -> None:
    conninfo = "postgresql://u:p%40ss@localhost/db"
    _validate_conninfo(conninfo)
    assert _parse_location(conninfo, {}) == ("localhost", "", "db")


@psycopg_available
@pytest.mark.parametrize(
    "conninfo",
    [
        "host=h password=a s3cret",
        "postgresql://u:s3cret@[h/db",
        "postgresql://u:s3@cret@h/db",
        "postgresql://u:1234/s3cret@h/db",
        "postgresx://u:s3cret@h/db",
    ],
)
def test__validate_conninfo_invalid_hides_the_password(conninfo: str) -> None:
    with pytest.raises(ValueError, match=r"Invalid PostgreSQL connection string") as info:
        _validate_conninfo(conninfo)
    assert ("cret" in str(info.value), info.value.__suppress_context__) == (False, False)


#######################################
#     Tests for _redact_conninfo      #
#######################################


@psycopg_available
@pytest.mark.parametrize(
    ("conninfo", "expected"),
    [
        pytest.param("postgresql://u:p@localhost:5432/db", URL, id="uri"),
        pytest.param("host=localhost dbname=db password=p", "postgresql://localhost/db", id="dsn"),
        pytest.param("", "postgresql:///", id="empty"),
        pytest.param("postgresql://u:se@cret@h/db", HIDDEN, id="at_in_password"),
        pytest.param("dbname='postgresql://u:p@h/db'", HIDDEN, id="uri_as_dbname"),
        pytest.param("dbname='password=p'", HIDDEN, id="string_as_dbname"),
    ],
)
def test__redact_conninfo(conninfo: str, expected: str) -> None:
    assert _redact_conninfo(conninfo, {}) == expected


@psycopg_available
def test__redact_conninfo_kwargs() -> None:
    assert _redact_conninfo(URL, {"dbname": "other"}) == "postgresql://localhost:5432/other"


######################################
#     Tests for _conninfo_to_uri     #
######################################


@psycopg_available
@pytest.mark.parametrize(
    ("conninfo", "uri"),
    [
        pytest.param("dbname=db", "postgresql:///db", id="dbname"),
        pytest.param(
            "host=h port=1 dbname=d user=u password=p",
            "postgresql://u:p@h:1/d",
            id="all",
        ),
        pytest.param(
            "host=h dbname=d user=u password='p@s:s/w?d#'",
            "postgresql://u:p%40s%3As%2Fw%3Fd%23@h/d",
            id="special_password",
        ),
        pytest.param("host=/var/run/pg dbname=d", "postgresql://%2Fvar%2Frun%2Fpg/d", id="socket"),
        pytest.param("host=::1 dbname=d", "postgresql://[::1]/d", id="ipv6"),
        pytest.param(
            "host=a,b port=1,2 dbname=d",
            "postgresql:///d?host=a%2Cb&port=1%2C2",
            id="several_servers",
        ),
        pytest.param("host=h password=p", "postgresql://:p@h/", id="password_only"),
        pytest.param(
            "host=h options='-c a=b'",
            "postgresql://h/?options=-c%20a%3Db",
            id="option_with_space",
        ),
    ],
)
def test__conninfo_to_uri(conninfo: str, uri: str) -> None:
    assert _conninfo_to_uri(conninfo) == uri


@psycopg_available
@pytest.mark.parametrize(
    "conninfo",
    [
        "host=h dbname=d user=u password='p@s:s/w?d#%'",
        "host=/var/run/pg dbname='a b' user='a@b'",
        "host=::1 port=5432 dbname=d",
        "host=a,b port=1,2 dbname=d",
        "host=h password=p options='-c a=b'",
    ],
)
def test__conninfo_to_uri_keeps_the_options(conninfo: str) -> None:
    parse = psycopg.conninfo.conninfo_to_dict
    assert parse(_conninfo_to_uri(conninfo)) == parse(conninfo)


@psycopg_available
def test_open_checks_the_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    store = PostgresStore(URL)
    error = RuntimeError("the driver is missing")
    monkeypatch.setattr("persista.store.postgres.check_psycopg", MagicMock(side_effect=error))
    with pytest.raises(RuntimeError, match=r"the driver is missing"):
        store.open()
    assert store.closed


@psycopg_available
@pytest.mark.parametrize(
    "conninfo",
    [
        "redis://user:s3cret@localhost:1/0",
        "user:s3cret@localhost",
        "host=localhost password=s3cret bogus",
        "password=s3cret host='unterminated",
    ],
)
def test_to_uri_malformed_string_hides_the_password(conninfo: str) -> None:
    store = PostgresStore(conninfo)
    with pytest.raises(ValueError, match=r"Invalid PostgreSQL connection string") as info:
        store.to_uri()
    assert "s3cret" not in "".join(traceback.format_exception(info.value))


@psycopg_available
def test_to_uri_does_not_parse_a_uri_with_invalid_characters() -> None:
    uri = f"postgresql://user:s3cret@ho{chr(0x2100)}st/db"
    assert PostgresStore(uri).to_uri() == uri


@psycopg_available
def test__build_queries() -> None:
    store = PostgresStore(URL, table="docs")
    assert store._select == 'SELECT key, value::text FROM "docs"'


@psycopg_available
def test__build_queries_pickle_codec() -> None:
    store = PostgresStore(URL, codec=PickleCodec())
    assert store._select == 'SELECT key, value FROM "store"'


########################################
#     Tests for _value_column_type     #
########################################


@pytest.mark.parametrize(
    ("name", "binary", "expected"),
    [("json", False, "JSONB"), ("pickle", True, "BYTEA"), ("yaml", False, "TEXT")],
)
def test__value_column_type(name: str, binary: bool, expected: str) -> None:
    codec = MagicMock(binary=binary)
    codec.name = name
    assert _value_column_type(codec) == expected


####################################
#     Tests for _validate_text     #
####################################


@pytest.mark.parametrize("payload", ["", "abc", "é"])
def test__validate_text(payload: str) -> None:
    assert _validate_text(payload) == payload


def test__validate_text_nul() -> None:
    with pytest.raises(ValueError, match=r"cannot keep a NUL character"):
        _validate_text(f"a{chr(0)}")


@psycopg_available
def test_repr_read_only() -> None:
    assert "read_only" in repr(PostgresStore(URL, read_only=True))


@psycopg_available
def test__init_schema_read_only_without_table_raises() -> None:
    store = PostgresStore(URL, read_only=True)
    store._table_columns = MagicMock(return_value=[])
    with pytest.raises(ValueError, match=r"has no table 'store'"):
        store._init_schema()
