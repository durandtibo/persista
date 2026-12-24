# `persista`: target state and the changes to reach it

This document describes the design that `persista` should have, then the changes to make to the
current implementation (`main`, `c2ec604`) to get there. It starts from the guarantees of the user
guides (`docs/docs/uguide/`, the **Properties** tables), the `BaseStore` docstring and `CLAUDE.md`.
It replaces the previous target state, whose changes were merged (#405 to #416).

The previous rounds made the behaviour of the backends consistent. What is left is mostly **the
same behaviour implemented several times**: two async models, two SQL implementations, two ways to
build a store from a configuration, two HTTP clients. The aim is one of each: **one place for the
async twins, one SQL store, one way to configure, one HTTP client**. Breaking changes are accepted,
and the future state is more important than the past one.

Items marked **[verified]** were reproduced by throw-away probes (Python 3.14.10, SQLite, DuckDB,
LMDB, PostgreSQL 16.16, a local Redis server, `redis` 8.2.1, `psycopg` 3.3.11, macOS, 8 cores;
scripts kept outside the repository). Items marked **[reading]** come from the code. On `main`, the
unit tests pass (3,903 passed, 3 skipped), and so do the integration tests with both servers
(11,642 passed, 20 skipped). Nothing in `src`, `tests` or `docs` was changed.

## 1. Properties

These are the rules that the target must satisfy. Each one should hold **by construction**, in one
place, and not by the discipline of each backend or caller.

### 1.1 The package

| Property               | Statement                                                                                                                      | Enforced by                                     |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------- |
| One contract           | Changing the backend of a store, and so of a cache or a record store, does not change the calling code.                        | `BaseStore`, one contract test on every backend |
| Sync and async parity  | Every operation that touches a backend has a sync method and an `a`-prefixed twin with the same arguments, results and errors. | the twin runs the sync method                   |
| No silent wrong result | An input that cannot be handled raises, and is not confused with another input.                                                | validation in the base classes                  |
| Explicit lifecycle     | A constructor does not connect. A closed object raises `RuntimeError` on every operation, before the arguments are checked.    | the base classes                                |
| One way to configure   | An object is built from its constructor arguments, written in code or as a `coola.factory` configuration.                      | no second mechanism                             |
| Optional libraries     | Importing a sub-package imports no optional library. A missing or broken one is reported when it is used.                      | `lazy_exports`, fallbacks                       |
| Layered                | `utils` ← `store` ← `cache` ← `http`, and `store` ← `record`.                                                                  | `import-linter`                                 |
| Secrets stay private   | No representation, log message or error of `persista` shows a password.                                                        | redaction in the server stores                  |
| Small extension        | A new backend implements the sync primitives only. A new codec implements four members and works with every backend.           | the base classes                                |

### 1.2 `persista.store`

| Property             | Statement                                                                                                   | Enforced by                       |
| -------------------- | ----------------------------------------------------------------------------------------------------------- | --------------------------------- |
| Key domain           | A key is a `str`, compared exactly. A backend that accepts fewer keys raises `ValueError` before it writes. | the base, the backend             |
| Value domain         | A value is a `dict` that the codec of the store can encode.                                                 | the codec                         |
| Round trip           | `get(key)` returns `codec.decode(codec.encode(value))`, **on every backend, without exception**.            | the store keeps the payload as is |
| Isolation            | Mutating a value given to or returned by a store never changes the stored value.                            | the codec, encoding before I/O    |
| Atomic conflicts     | `raise`, `skip` and `merge` are atomic against the other writers of the same data.                          | `_update`                         |
| One conflict rule    | Two writes of one key in one call or batch follow `on_conflict`, like two calls.                            | `collect_items`                   |
| One filter semantics | `filter` compares top-level fields with the types of JSON. A database query only selects candidates.        | `matches_filter`                  |
| Bounded reads        | An iteration holds at most `batch_size` values, and a `filter` its matches and one batch.                   | the base                          |
| Stable iteration     | A key present during a whole iteration is yielded exactly once.                                             | `_iter_batches`                   |
| Read only            | A read-only store never writes, and every write raises the same error, **on every backend**.                | the base                          |
| Owned data           | A store only reads, counts and clears the data under its own path, table or namespace.                      | the backend                       |

### 1.3 `persista.cache`, `persista.record`, `persista.http`

| Property                  | Statement                                                                                                           |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| Cache: hit or miss        | A hit returns the stored value as the codec reads it back. An expired or absent key is a miss.                      |
| Cache: reads do not write | `get`, `contains` and `get_many` never modify the store. Only writes, `delete`, `clear` and `purge` do.             |
| Cache: no false hit       | Two memoized calls share a key only if their functions have the same name and their arguments equal and same types. |
| Cache: one TTL rule       | `None` never expires, `0` deletes, a negative or `NaN` value raises.                                                |
| Records: one equality     | `==`, filters and id derivation agree. `1`, `"1"` and `True` differ, `1` and `1.0` are equal.                       |
| Records: thin layer       | `RecordStore` converts records and delegates to a `BaseStore`. It validates nothing by itself.                      |
| HTTP: transparent         | A request behaves as with the wrapped `httpx` client, plus retries and an optional cache.                           |
| HTTP: safe retries        | Only idempotent methods are retried by default, after a delay between `0` and `max_delay`.                          |
| HTTP: sound cache         | A cached response is served only for a request with the same method, URL, headers, body and redirect setting.       |

### 1.4 Not guaranteed

Transactions across calls, iteration order, the cancellation of an async call that already runs, a
single computation on concurrent cache misses, a size limit of the cache, and the rewriting of
library errors. Memoized functions are told apart by name only. Decoding a `pickle` payload can
execute arbitrary code.

## 2. Constraints

1. **Simple and easy to maintain.** `src` is 13,687 lines. A change that adds behaviour must remove
   code or reuse a shared piece.
2. **Breaking release.** The package is in alpha (`0.0.4a3`). No adapter, alias or deprecation
   period. The migration page lists the changes.
3. **No slower on the sync paths** (`get`, `get_many`, `set_many`, indexed `filter`). The async
   paths of the server stores change, with a measured cost (section 4.1).
4. **`CLAUDE.md` applies**: keyword-only options, guarded imports, one pull request per change.

## 3. What differs today

| #   | Finding                                                                                                                                                                                                                                                                                                                                                                    | Status                                 |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------- |
| F1  | **Two async models.** Most backends run the sync code in a thread. `RedisStore` and `PostgresStore` implement every primitive twice with a native driver, which adds `LoopClients` (237 lines), `_AsyncConnection`, `_aclose`, `_check_close`, `_close_in_event_loop`, ten async primitives in the base, and the rule that `close()` raises while an async client is open. | [reading]                              |
| F2  | The native async connection of `PostgresStore` runs **one operation at a time**, so it gives no concurrency over a worker thread. With `gather(64)`: 92 µs per `get` native, 88 µs in a thread.                                                                                                                                                                            | [verified]                             |
| F3  | 500 concurrent `aget` on a `RedisStore` raise `MaxConnectionsError` with the native client, and succeed through threads.                                                                                                                                                                                                                                                   | [verified]                             |
| F4  | **Two SQL implementations.** `PostgresStore` (1,221 lines) does not use `SQLStore`, and repeats the keyset iteration, the filter and the chunking.                                                                                                                                                                                                                         | [reading]                              |
| F5  | **The round trip has a backend exception.** `JSONB` reads `-0.0` as `0.0` and loses the key order, and `_to_jsonb` rewrites large numbers with a regular expression to limit the damage.                                                                                                                                                                                   | [reading]                              |
| F6  | **`read_only` is not a property of a store.** Only SQLite, DuckDB and LMDB have it, and a write raises `sqlite3.OperationalError`, `duckdb.InvalidInputException` or `lmdb.ReadonlyError`. Redis and PostgreSQL carry their own "has no read_only option" check.                                                                                                           | [verified]                             |
| F7  | **URIs duplicate the configuration, and lose it.** `store_from_uri(InMemoryStore(codec=PickleCodec()).to_uri())` has a `JsonCodec`, and so does a `NullStore`. `InMemoryStore`, `RedisStore` and `PostgresStore` accept `from_uri("sqlite:/tmp/x.db")`. The guide lists six limitations. The guide also documents `coola.factory.resolve_object`, which has none of them.  | [verified]                             |
| F8  | **A cache read writes.** `get` deletes an expired entry, and can remove the value that another writer stored in between.                                                                                                                                                                                                                                                   | [reading]                              |
| F9  | **Checks are not in the same order.** On a closed store, `RecordStore.get_many([1])` and `Cache.get_many([1])` raise `TypeError`, a store raises `RuntimeError`. `set("a", {}, on_conflict=None)` raises `AttributeError`. `Record(id=1, ...)` is accepted and fails when it is stored.                                                                                    | [verified]                             |
| F10 | **Two HTTP stacks.** `persista.http.requests` is a second client with its own retry loop, errors and extra, sync only, `GET` only, without a cache.                                                                                                                                                                                                                        | [reading]                              |
| F11 | **Code outside the purpose of the library.** `record.analysis` (about 1,400 lines: near-duplicates, Bloom filter, statistics, a `rich` report) and `record.fake` do not persist or cache anything. `persista.testing` ships pytest marks used by the tests of `persista`.                                                                                                  | [reading]                              |
| F12 | **The guides contradict the code.** `uguide/record.md` says that `==` makes `{"x": 1}` equal to `{"x": True}` (it does not). `uguide/store.md` says that the sync PostgreSQL connection is not reopened (the `connection` property reopens it).                                                                                                                            | [verified] (first), [reading] (second) |

What is right and must not regress: one public implementation in `BaseStore`; the codec protocol
that works with every store; one filter predicate applied to decoded values; atomic conflicts with a
retried transaction; keyset iteration; the canonical encoding of the memoized keys; one
`RetryPolicy`; lazy optional libraries; redacted secrets.

## 4. Target design

### 4.1 One async model

A backend implements the sync primitives only. `BaseStore` writes each async twin once, on top of
the sync method:

```text
aget / aget_many / ...  ->  _run_in_thread(self.get_many, ...)
                             thread-safe backend: asyncio.to_thread
                             other backends: the worker thread of the store (as today)
```

- Removed: `loop_clients.py`, the ten `_a*` primitives, `_aclose`, `_check_close`,
  `_close_in_event_loop`, `_AsyncConnection`, the async clients of Redis and PostgreSQL.
  `close()` always works, and `aclose()` is `close()` in a thread.
- The write methods validate and encode **in the event loop** before the thread starts, so a value
  mutated by another task during the call is not read by the thread. The iteration keeps the lock
  that stops a cancelled batch from being closed while it is read.
- `redis.Redis` is thread safe (a connection pool), so `RedisStore` keeps `_thread_safe = True`.

Measured cost, against a server on the same machine **[verified]**:

| `get`, µs per call       | native | thread |
| ------------------------ | ------ | ------ |
| Redis, sequential        | 139    | 168    |
| Redis, `gather(64)`      | 34     | 80     |
| PostgreSQL, sequential   | 73     | 102    |
| PostgreSQL, `gather(64)` | 92     | 88     |

The thread hop adds about 30 µs, small next to a network round trip. The real loss is the
concurrency of Redis: the default executor has `min(32, cpu + 4)` threads (12 on this machine), so
at most that many commands are in flight, instead of 100. An application that needs more calls
`loop.set_default_executor`, or uses `aget_many`. Cancelling a call no longer stops it on the two
server stores, so their timeouts (`socket_timeout`, `statement_timeout`) are the limit. This is
decision D1.

### 4.2 One SQL store

`PostgresStore` subclasses `SQLStore`. `SQLStore` takes the table name and the parameter marker from
the subclass, and one statement form works on the three databases:
`INSERT ... ON CONFLICT (key) DO UPDATE SET value = excluded.value` **[verified]** (SQLite, DuckDB,
PostgreSQL).

`SQLStore._update` must **update** the keys that it read and **upsert** only the new ones. In a
`REPEATABLE READ` transaction of PostgreSQL, an upsert fails with a serialization error after a
concurrent update or insert, but after a concurrent delete it inserts the row again, with a value
merged from the deleted one **[verified]**. `UPDATE` fails in that case, as today.

`PostgresStore` then only keeps what is particular to it: the connection and its reconnection, the
`REPEATABLE READ` statement and the retry on conflict, the advisory lock of the creation of the
table, the key checks, the `unnest` upsert (batch writes are 1.8 to 2.2 times faster than
`executemany`, 4.9 ms against 8.8 ms for 1,000 rows **[verified]**) and the server-side cursor of
`filter`.

All the SQL stores then have a keyword-only `table` option, which removes the limit "a SQL database
file always uses the table `store`". The `UniqueViolation` handling and `_plan_statements` are
removed: a concurrent insert is now a serialization failure.

### 4.3 A `json` column in PostgreSQL

The `value` column of the JSON codec becomes `json` instead of `jsonb`. `json` keeps the text of the
payload, so `-0.0`, large floats and the order of the keys are read back unchanged **[verified]**:
the round trip has no exception, and `_expand_number` and its regular expression are deleted.

The NUL character stays rejected: `->>` on a row that contains `\u0000` anywhere fails the whole
query **[verified]**.

`filter` uses one expression for strings and integers, `value->>'field' = ANY(%s)`, with
`['7', '7.0']` for the integer 7 (and `'-0.0'` for 0). One B-tree index per field serves both
**[verified]** (index scan on 100,000 rows), and the GIN index and its warnings go away. The
predicate still decides, so the string `"7"` that the query selects is not returned for `7`. As
today, a number that another program wrote in another form (`7.00`) is not selected.

An existing table is rejected by the layout check. The migration page gives the statement:
`ALTER TABLE store ALTER COLUMN value TYPE json USING value::text::json`.

### 4.4 Read only is a property of `BaseStore`

`BaseStore.__init__(*, codec=None, read_only=False)`. Every write method (`set*`, `delete*`,
`clear`) raises `PermissionError` on a read-only store, after the open check and before anything
else. Every backend gets the option. A backend still opens its driver read-only when it can (SQLite,
DuckDB, LMDB), as a second protection.

### 4.5 A smaller filter primitive

`_filter(fields, select)` and `_afilter` are the only primitives that take the lock and check that
the store is open. They are replaced by
`_iter_candidates(fields) -> Iterator[dict[str, Payload]]`, whose default is
`_iter_batches(256)`. The base takes the lock, iterates, and applies the predicate. A SQL store
yields the batches of one query.

Behaviour change: on a backend that is not thread safe, `filter` holds the lock for the whole scan,
as the SQL stores do today, and no longer for one batch at a time.

### 4.6 One way to configure

Remove `to_uri`, `from_uri`, `store_from_uri`, `register_scheme`, `uri.py`, `registry.py` and
`encode_sql_uri`/`decode_sql_uri`. A store is configured with `resolve_object`, which keeps every
option, including the codec:

```python
config = {"_target_": "persista.store.RedisStore", "url": url, "namespace": "documents"}
store = resolve_object(config, cls=BaseStore)
```

A backend then implements no URI method, and `to_uri` is no longer the one place that returns a
password. This is decision D2.

### 4.7 Cache

- An expired entry is a miss and is **not deleted by the read**. `purge` reclaims it, and a new
  write replaces it. `get`, `contains` and `get_many` work on a read-only store, and the race of F8
  is gone.
- `Cache` checks that it is open before it validates its arguments.
- `Cache`, `memoize`, `cached`, `get_cache` and `set_cache` do not change otherwise.

### 4.8 Records

- `Record` checks that `id` is a `str` when it is built.
- `RecordStore.get_many` checks that the store is open before it reads the ids.
- `persista.record.analysis`, `record.fake`, and so the `faker` and `rich` extras, are removed
  (decision D4). `Record`, `RecordStore`, the filters and `sort_by_metadata` stay.
- The two definitions of the equality (`values_equal`, and the canonical encoding with
  `numbers_by_value`) stay, because one is fast on filters and the other gives a hash. One
  parametrised test must state that they agree on every pair of samples that both accept.

### 4.9 HTTP

- Remove `persista.http.requests`, `fetch_response`, the `requests` extra and its fallback
  (decision D3). `HttpClient().get(url)` replaces it.
- `persista.http.httpx.client` moves to `persista.http.client`, and `HttpClient` and
  `AsyncHttpClient` are exported by `persista.http`, without importing `httpx`.

### 4.10 Smaller rules

- `on_conflict` is exactly one of the four values of `OnConflict` (`coola.validation.validate_in`).
  `normalize_on_conflict` and its case and space folding are removed.
- `check_*` functions that validate an argument or a state are renamed `validate_*` (issue #418).
  `check_<library>` keeps its name, which follows `coola`.
- `persista.testing.fixtures` moves to `tests/` (decision D5).

## 5. Public API after the change

```python
from persista.store import (
    BaseStore,  # (*, codec=None, read_only=False)
    Codec,
    JsonCodec,
    PickleCodec,
    OnConflict,
    InMemoryStore,
    NullStore,
    FileStore,  # (path, ...)
    SQLiteStore,  # (database, *, table="store", ...)
    DuckDBStore,  # (database, *, table="store", ...)
    LmdbStore,
    PostgresStore,  # (conninfo, *, table="store", ...)
    RedisStore,  # (url, *, namespace="persista", ...)
)
from persista.cache import MISSING, Cache, cached, get_cache, set_cache
from persista.http import AsyncHttpClient, HttpClient
from persista.record import Record, filter_by_metadata, sort_by_metadata  # and the other filters
from persista.record.store import RecordStore
```

The primitives of a backend are `_open`, `_close`, `_get_many`, `_put_many`, `_update`,
`_delete_many`, `_clear`, `_count` and `_iter_batches`, with the optional `_contains_many`,
`_iter_candidates` and `_iter_key_batches`.

## 6. Changes to reach the target state

One branch and one pull request per step. Each step updates the guides, the docstrings, the
migration page and, where it names something removed, `CLAUDE.md`. The order keeps every step
releasable.

| Step | Change                                                                                                                           | Breaking        |
| ---- | -------------------------------------------------------------------------------------------------------------------------------- | --------------- |
| 1    | Fix the two contradictions of the guides (F12).                                                                                  | no              |
| 2    | Cache reads do not write (F8, 4.7).                                                                                              | yes (behaviour) |
| 3    | Order of the checks, exact `on_conflict`, `str` record ids, `validate_*` names (F9, 4.8, 4.10, #418).                            | yes             |
| 4    | `read_only` on `BaseStore` (F6, 4.4).                                                                                            | yes             |
| 5    | One async model (F1 to F3, 4.1). Benchmark gate.                                                                                 | yes (behaviour) |
| 6    | `_iter_candidates` (4.5).                                                                                                        | yes (custom)    |
| 7    | `PostgresStore` on `SQLStore`, `table` on the SQL stores (F4, 4.2). Benchmark gate.                                              | no              |
| 8    | `json` column and one filter expression in PostgreSQL (F5, 4.3).                                                                 | yes (tables)    |
| 9    | Remove the URIs (F7, 4.6).                                                                                                       | yes             |
| 10   | Remove `persista.http.requests`, flatten `persista.http` (F10, 4.9).                                                             | yes             |
| 11   | Remove `record.analysis` and `record.fake`, move the test marks (F11, 4.8). Update `EXTRA_MODULES` of `tests/package/checks.py`. | yes             |

Step 5 comes before step 7, so that the shared SQL store has no async code to port.

## 7. Tests and gates

The conventions of `CLAUDE.md` apply. Each property of section 1 has a test that names it.

- **Contract tests** (`tests/integration/store/test_contract.py`, `test_consistency.py`), on every
  backend, sync and async: round trip of `-0.0`, a large float, and the order of the keys (fails on
  `main` for PostgreSQL); every write of a read-only store raises `PermissionError` and changes
  nothing; the closed check comes before the argument checks.
- **Async**: a value mutated by another task after `aset_many` starts is not stored; a cancelled
  iteration does not close a batch that is being read; 500 concurrent `aget` on Redis succeed.
- **SQL**: two writers with a concurrent update, insert and **delete** between the read and the
  write of `merge`, on the real server; the delete case must fail if `_update` upserts every key.
- **Filter on PostgreSQL**: `EXPLAIN` shows the index for a string and an integer; `0`, `-0.0`,
  `1.0`, `2**53 - 1`, and a string that equals the number.
- **Cache**: an expired read leaves the entry in the store; `purge` removes it.
- **Equality**: `values_equal(a, b) == (encode_value(a) == encode_value(b))` on a cross product of
  samples.
- **Benchmark gate** (`tests/benchmarks/`): sync `get`, `get_many`, `set_many` and indexed `filter`
  must not be slower than `main` on SQLite and PostgreSQL. The async numbers of 4.1 are measured
  again and reported in the pull request of step 5.
- Every removed module removes its tests. Coverage of the changed code stays at 100 %.

## 8. Decisions for the maintainer

**D1. Drop the native async drivers?** _Recommended: yes._ One async model removes several hundred
lines and the event-loop rules, and PostgreSQL gains nothing from its native connection (F2). The
price is the Redis concurrency of 4.1. Alternative: keep native async for Redis only, which keeps
`LoopClients`, the async primitives of the base, and the `close()` rule.

**D2. Remove the URIs?** _Recommended: yes_, unless an application stores or exchanges them.
Alternative: keep them, put the codec in the scheme of every store that can carry it, and make each
`from_uri` reject a foreign scheme. That fixes F7 in part and keeps about 600 lines.

**D3. Remove the `requests` client?** _Recommended: yes._ Alternative: keep it as it is; it shares
`RetryPolicy` already, so its cost is one loop and one extra.

**D4. Remove `record.analysis` and `record.fake`?** _Recommended: yes_, to a separate package if
they are used. This is a choice about the scope of the product more than about its design, and no
other step depends on it.

**D5. Keep `persista.testing`?** _Recommended: no._ It is useful only if other projects import the
marks.

**D6. `PermissionError` for a read-only store?** _Recommended: yes_, a standard exception that says
what happened. It is a subclass of `OSError`, and `FileStore` also raises it when the file system
refuses a write. Alternative: an exception class of `persista`, which tells the two apart.

## 9. Not covered

- New backends, such as Valkey (issue #56). With one async model it needs the sync primitives only.
- Issue #62 (`# type: ignore`): `src` has none left **[verified]** (`grep`), so it can be closed.
- A per-key TTL, a size limit or eviction of the cache.
- `FileStore` does not flush to the disk (`fsync`); the guide says so.
- Two memoized functions with the same module and qualified name share their results, such as two
  branches of a factory **[verified]**. A stable identity of the code across Python versions does
  not exist; `key=` is the answer.

## Appendix: effect on the size of the package

Estimates from the line counts of the modules, not measured on a prototype. The gate is the
behaviour (sections 1 and 7), not the size.

| Change                                                                    | Lines of `src` removed    |
| ------------------------------------------------------------------------- | ------------------------- |
| One async model (4.1)                                                     | about 700                 |
| `PostgresStore` on `SQLStore` and `json` (4.2, 4.3), after the async code | about 500                 |
| URIs (4.6)                                                                | about 600                 |
| `requests` client (4.9)                                                   | about 200                 |
| `record.analysis`, `record.fake`, test marks                              | about 1,600               |
| `read_only`, `_iter_candidates`, small rules                              | about 0                   |
| **Total**                                                                 | **about 3,600 of 13,687** |
