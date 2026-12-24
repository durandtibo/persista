# `persista`: target state and the changes to reach it

This document describes the design that `persista` should have, then the changes to make to the
current implementation (`main`, `ba8527f`) to get there. It starts from the guarantees of the user
guides (`docs/docs/uguide/`, the **Properties** tables), the `BaseStore` docstring and `CLAUDE.md`.
It replaces the previous target state, whose changes were merged (#421 to #429).

The store layer is now in good shape: one implementation in `BaseStore`, one async model, one SQL
store. What is left is at the edges: **a guarantee that one backend does not keep, an HTTP wrapper
that re-implements `httpx`, a default cache that only grows, and a few rules that differ from one
place to another**. Breaking changes are accepted, and the future state is more important than the
past one.

Items marked **[verified]** were reproduced by throw-away probes (Python 3.14.10, `httpx` 0.29.0,
macOS; scripts kept outside the repository). Items marked **[reading]** come from the code. On
`main`, the unit tests pass (4,638 passed, 3 skipped), and so do the integration tests with a local
Redis and PostgreSQL server (11,914 passed, 17 skipped). Nothing in `src`, `tests` or `docs` was
changed.

## Constraints

1. **Simple and easy to maintain.** A change that adds behaviour must remove code, reuse a shared
   piece, or fix a broken property. Prefer the extension point of a library over a wrapper around it.
2. **Breaking release.** The package is in alpha (`0.0.4a3`). No adapter, alias or deprecation
   period. The migration page lists the changes.
3. **No slower on the sync paths** of the stores (`get`, `get_many`, `set_many`, indexed `filter`).
4. **`CLAUDE.md` applies**: keyword-only options, guarded imports, one pull request per change.
5. **Used by downstream code, so kept**: `persista.record.analysis`, `persista.record.fake` and
   `persista.testing`, with their import paths.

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
| Absent value           | A field that is absent and a field that is `None` are treated the same way by every filter, sort and analysis.                 | one rule, stated once                           |
| Keyword options        | Every optional argument that changes a behaviour is keyword-only.                                                              | signatures                                      |
| Optional libraries     | Importing a sub-package imports no optional library. A missing or broken one is reported when it is used.                      | `lazy_exports`, fallbacks                       |
| Layered                | `utils` ← `store` ← `cache` ← `http`, and `store` ← `record`.                                                                  | `import-linter`                                 |
| Secrets stay private   | No representation, log message or error of `persista` shows a password.                                                        | redaction in the server stores                  |
| Extend, do not wrap    | Where a library has an extension point, `persista` plugs into it and keeps the interface of the library.                       | `httpx` transports                              |
| Small extension        | A new backend implements the sync primitives only. A new codec implements four members and works with every backend.           | the base classes                                |

### 1.2 `persista.store`

| Property             | Statement                                                                                          | Enforced by                       |
| -------------------- | -------------------------------------------------------------------------------------------------- | --------------------------------- |
| Key domain           | A key is a `str`, compared exactly. A backend that accepts fewer keys raises before it writes.     | the base, the backend             |
| Value domain         | A value is a `dict` that the codec of the store can encode.                                        | the codec                         |
| Round trip           | `get(key)` returns `codec.decode(codec.encode(value))` on every backend.                           | the store keeps the payload as is |
| Isolation            | Mutating a value given to or returned by a store never changes the stored value.                   | the codec                         |
| Atomic conflicts     | `raise`, `skip` and `merge` are atomic against the other writers of the same data, **everywhere**. | `_update`                         |
| One conflict rule    | Two writes of one key in one call or batch follow `on_conflict`, like two calls.                   | `collect_items`                   |
| One filter semantics | `filter` compares top-level fields with the types of JSON. A query only selects candidates.        | `matches_filter`                  |
| Bounded reads        | An iteration holds at most `batch_size` values. A backend that can page its keys does.             | the backend                       |
| Stable iteration     | A key present during a whole iteration is yielded exactly once.                                    | `_iter_batches`                   |
| Read only            | A read-only store never writes, and every write raises `PermissionError`.                          | the base                          |
| Owned data           | A store only reads, counts and clears the data under its own path, table or namespace.             | the backend                       |

### 1.3 `persista.cache`, `persista.record`, `persista.http`

| Property                    | Statement                                                                                                           |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| Cache: hit or miss          | A hit returns the stored value as the codec reads it back. An expired or absent key is a miss.                      |
| Cache: reads do not write   | `get`, `contains` and `get_many` never modify the store. A read-only cache can serve every read.                    |
| Cache: no false hit         | Two memoized calls share a key only if their functions have the same name and their arguments equal and same types. |
| Cache: bounded default      | The process-wide default cache does not keep an unbounded number of expired entries.                                |
| Cache: one TTL rule         | `None` never expires, `0` deletes, a negative or `NaN` value raises.                                                |
| Records: one equality       | `==`, filters and id derivation agree. `1`, `"1"` and `True` differ, `1` and `1.0` are equal.                       |
| Records: thin layer         | `RecordStore` converts records and delegates to a `BaseStore`.                                                      |
| HTTP: the client is `httpx` | Every method and option of the `httpx` client keeps its meaning, with or without retries and cache.                 |
| HTTP: safe retries          | Only idempotent methods are retried by default, never sooner than the server asks.                                  |
| HTTP: faithful cache        | A response from the cache has the URL, status, headers and content of the one that the server sent.                 |
| HTTP: sound cache           | A cached response is served only for a request with the same method, URL, headers and body.                         |

### 1.4 Not guaranteed

Transactions across calls, iteration order, the cancellation of an async call that already runs, a
single computation on concurrent cache misses, a size limit on the live entries of a cache, and the
rewriting of library errors. Memoized functions are told apart by name only. Decoding a `pickle`
payload can execute arbitrary code.

## 2. What differs today

| #   | Finding                                                                                                                                                                                                                                                                                                                           | Status                       |
| --- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------- |
| F1  | **`FileStore` conflicts are atomic for one instance only.** Two instances on one directory that each `merge` 200 fields into one key keep 200 of the 400. `SQLiteStore` keeps all of them. The guide documents the limit, but changing the backend then changes the result.                                                       | [verified]                   |
| F2  | **A cached response is not the one of the server.** After a redirect, a hit reports the requested URL and not the final one, has no `history`, and joins repeated headers (`['1', '2']` becomes `['1, 2']`). The last two are documented, the URL is not.                                                                         | [verified]                   |
| F3  | **`HttpClient` re-implements `httpx`.** It exposes five verbs (no `head`, `options`, `stream` or `send`), and needs its own rules for `auth`, event hooks, redirects, one-shot bodies, header iterables and a closed client, written for a sync and an async class (793 lines in `client.py`).                                    | [reading]                    |
| F4  | **A retry can come sooner than the server asked**: a `Retry-After` above `max_delay` is cut to `max_delay`. The exponential delay has no jitter.                                                                                                                                                                                  | [reading]                    |
| F5  | **The default cache only grows.** Reads do not delete, and nothing calls `purge`: 10,000 expired entries stay in memory. `cached` uses that cache.                                                                                                                                                                                | [verified]                   |
| F6  | **A read-only cache fails after the work.** `get_or_compute` calls the function, then raises `PermissionError`.                                                                                                                                                                                                                   | [verified]                   |
| F7  | **`filter_by_metadata_range` keeps `NaN`** in every range. A `None` value raises `TypeError` there and in `sort_by_metadata`, while the equality filters treat `None` as absent.                                                                                                                                                  | [verified]                   |
| F8  | **The metadata report reads keys as markup.** The key `[bold]title` is shown as `title`, and `a[/b]` raises `MarkupError`.                                                                                                                                                                                                        | [verified]                   |
| F9  | **Guides contradict the code.** `package.md` and `store.md` still say that PostgreSQL loses `-0.0` and the key order (fixed by #427) and that SQL stores always use the table `store` (#426). `package.md` names `requests` (removed by #429). The `SQLStore` docstring says that the codec must be named `"json"` or `"pickle"`. | [reading]                    |
| F10 | **Leftovers.** `persista.testing.fixtures` still exports `requests_available` (#429), and the `psycopg` stand-in defines names that `src` no longer uses (`sql`, `pq`, `UniqueViolation`).                                                                                                                                        | [verified]                   |
| F11 | **Repeated code in the stores.** Seven `_display_fields` methods, which disagree (`InMemoryStore` and `NullStore` do not show the codec, the others do). Redis and LMDB each encode keys with a fast path and an error. File, Redis and LMDB each turn a payload into bytes. PostgreSQL has its own copy of `value_column_type`.  | [verified] (repr), [reading] |
| F12 | **`LmdbStore` loads every key to iterate**, although LMDB can page its sorted keys as the SQL stores do.                                                                                                                                                                                                                          | [reading]                    |
| F13 | **Optional arguments are positional**: `batch_size` (stores and record stores), `n_sample_values`, `lower`, `upper`, `seed`.                                                                                                                                                                                                      | [reading]                    |

What is right and must not regress: one public implementation in `BaseStore`; the codec protocol;
one filter predicate on decoded values; atomic conflicts in the database stores; one async model;
one SQL store; the canonical encoding of the memoized keys; one `RetryPolicy`; lazy optional
libraries; redacted secrets.

## 3. Target design

### 3.1 `FileStore` locks its directory

Every write (`_put_many`, `_update`, `_delete_many`, `_clear`) takes an exclusive `fcntl.flock` on
`<path>/.persista.lock`, whose name is never the file of a key. Reads take no lock: a file is
replaced atomically. A probe with this lock kept the 400 fields of F1 **[verified]**.

The limits to document: the lock is advisory, so it only holds between `persista` writers; it is not
reliable on every network file system; `fcntl` does not exist on Windows, which the classifiers do
not list, so there the store keeps today's behaviour (decision D1).

### 3.2 HTTP: two transports instead of two client wrappers

`httpx` already has the extension point that retries and caching need. `HttpClient` and
`AsyncHttpClient` are replaced by transports, and the application uses a plain `httpx` client:

```python
import httpx
from persista.http.httpx import CacheTransport, RetryTransport

transport = CacheTransport(RetryTransport(httpx.HTTPTransport()), cache=cache)
with httpx.Client(transport=transport, follow_redirects=True) as client:
    response = client.get(url)
```

- `RetryTransport(transport, *, policy=RetryPolicy())` and
  `CacheTransport(transport, *, cache, cacheable_methods=("GET",))`, plus their async twins. Each
  does one thing, and each works alone.
- A transport receives the final request, after `base_url`, cookies and `auth`, and one request per
  redirect. The key is the method, URL, headers and body. A request is cached or retried only if its
  body is not a one-shot stream (`isinstance(request.stream, httpx.ByteStream)`).
- The entry keeps the status, the list of header pairs and the raw bytes of the body (as text and
  base64, so that a JSON store still works). Nothing is decoded or stripped.
- Cached statuses: 2xx, 301 and 308. A response with `Set-Cookie` is not cached, so a hit never
  applies an old cookie.
- Per request: `extensions={"persista_retry": policy}` and `extensions={"persista_cache": False}`.

A prototype of the cache transport returned the same final URL, repeated headers and `history` on a
miss and on a hit, served `iter_raw` from the cache, and made no network call on the hit
**[verified]** (it cached every status below 400, and had no retries).

What changes for the caller, and must be on the migration page:

- A 4xx or 5xx response no longer raises: call `raise_for_status`, as with `httpx`.
- `httpx` ignores the proxy environment variables when a transport is given **[verified]** (source
  of `httpx.Client`). Proxies, `verify` and `http2` are options of the inner transport.
- A request with `auth` is now cached, under a key that contains its `Authorization` header, like a
  request with that header today (decision D3).
- A temporary redirect (302, 307) is sent again on every call, and only its target is cached.
- On a cacheable miss, the whole body is read, also inside `client.stream`.

`RetryPolicy` also changes (F4): no retry when `Retry-After` exceeds `max_delay` (the response is
returned), and a random jitter on the exponential delay.

### 3.3 Cache

- `Cache(..., auto_purge=False)`. With `True`, a write calls `purge` once the number of entries
  written since the last one exceeds the number of entries that survived it (and at least 1,024). The
  cost per write is constant on average, and the store holds at most about twice the live entries.
  The default cache of `get_cache` turns it on (F5, decision D2).
- On a read-only store, `get_or_compute` and `aget_or_compute` return the computed value without
  writing it (F6). `set` still raises.

### 3.4 Records and analyses

- `None` is an absent value (F7): `sort_by_metadata` treats it as missing (`keep_missing`), and
  `filter_by_metadata_range` excludes it.
- `filter_by_metadata_range` keeps a value only if `lower <= value <= upper` is true, so `NaN` is
  excluded. The test is written with `>=` and `<=`, not as the negation of `<` and `>`.
- The report escapes the title, the keys and the type names with `rich.markup.escape` (F8).

### 3.5 Less code in the stores

- `BaseStore._display_fields` adds `closed`, `codec` and `read_only` once, after the fields of a new
  `_location()` hook that returns the redacted path, URL or table (F11).
- One `encode_keys` and one `payload_to_bytes` helper, with their own tests.
- `value_column_type` takes the name of the binary type, and PostgreSQL uses it.
- `LmdbStore._iter_batches` and `_iter_key_batches` read one page after the last key
  (`cursor.set_range`), so `_snapshot_keys` is removed. As with the SQL stores, a key written during
  an iteration may then be yielded (F12).

### 3.6 Small rules

- `batch_size`, `n_sample_values`, `lower`, `upper` and `seed` are keyword-only (F13).
- `requests_available` and the unused stand-ins are removed (F10, decision D4).

## 4. Public API after the change

```python
from persista.store import (  # unchanged
    BaseStore,
    Codec,
    JsonCodec,
    PickleCodec,
    OnConflict,
    InMemoryStore,
    NullStore,
    FileStore,
    SQLiteStore,
    DuckDBStore,
    LmdbStore,
    PostgresStore,
    RedisStore,
)
from persista.cache import MISSING, Cache, cached, get_cache, set_cache  # Cache(auto_purge=)
from persista.http.httpx import (
    AsyncCacheTransport,
    AsyncRetryTransport,
    CacheTransport,
    RetryTransport,
)
from persista.http.retry import RetryPolicy
from persista.record import Record, filter_by_metadata, sort_by_metadata  # and the other filters
from persista.record.store import RecordStore
```

## 5. Changes to reach the target state

One branch and one pull request per step. Each step updates the guides, the docstrings and the
migration page. The order puts the fixes first, and keeps every step releasable.

| Step | Change                                                                      | Breaking        | PR   |
| ---- | --------------------------------------------------------------------------- | --------------- | ---- |
| 1    | Fix the guides and the docstrings (F9).                                     | no              | #436 |
| 2    | Range filter, sort and `None`; escape the report (F7, F8).                  | yes (behaviour) | #437 |
| 3    | `FileStore` locks its directory (F1).                                       | no              | #438 |
| 4    | Read-only `get_or_compute`, `auto_purge` (F5, F6).                          | yes (behaviour) | #439 |
| 5    | HTTP transports and `RetryPolicy` rules; remove the two clients (F2 to F4). | yes             | #440 |
| 6    | Shared repr and encoding helpers (F11).                                     | yes (repr)      | #441 |
| 7    | Paged iteration in `LmdbStore` (F12). Benchmark gate.                       | yes (behaviour) | #442 |
| 8    | Keyword-only arguments and leftovers (F10, F13).                            | yes             | #443 |

## 6. Tests and gates

The conventions of `CLAUDE.md` apply. Every finding that is a bug gets a regression test that fails
on `main`.

- **`FileStore`**: an integration test with two instances, and one with two processes, that `merge`
  into one key; `raise` succeeds for one writer only. `FileStore` then passes the same concurrency
  contract as the database stores.
- **HTTP**: unit tests on `httpx.MockTransport`; integration tests against the local server, without
  patching: redirect, repeated headers, compressed body, `stream`, `auth`, `Set-Cookie`, a one-shot
  body, `Retry-After` above `max_delay`, sync and async.
- **Cache**: after many expiring writes, the store of an `auto_purge` cache holds a bounded number of
  entries; a read-only miss returns the value and writes nothing.
- **Records**: `NaN` and `None` for each bound of the range filter and for the sort; markup in a key.
- **Iteration**: `LmdbStore` yields each key that is present during the whole iteration once, with
  concurrent writes and deletes.
- **Benchmark gate** (`tests/benchmarks/`): sync paths of the stores, and `LmdbStore` iteration,
  compared with `main`. The pull request of step 3 reports the cost of the lock on writes.

## 7. Decisions for the maintainer

**D1. Lock `FileStore` with `flock`?** _Recommended: yes._ A few lines of the standard library remove
the one exception to atomic conflicts. Alternative: keep the documented limit.

**D2. Purge the default cache automatically?** _Recommended: yes._ One write in many pays for a full
scan. Alternative: document that a long-running process calls `get_cache().purge()`.

**D3. Replace `HttpClient` and `AsyncHttpClient` with transports?** _Recommended: yes._ This is the
largest break of this document: the raised errors, the proxy variables and the caching of `auth`
change. Downstream use of `persista.http` was not checked. Alternative: keep the clients and fix F2
inside them (store the final URL and the header pairs), which keeps F3.

**D4. Remove `requests_available`?** _Recommended: yes_, unless the downstream code that uses
`persista.testing` imports it, which was not checked.

**D5. Change the signatures of `record.analysis` and `record.fake`** (keyword-only, F13)?
_Recommended: yes._ The modules stay, but downstream calls that pass these arguments by position
would break.

## 8. Not covered

- New backends, such as Valkey (issue #56). It needs the sync primitives only.
- Issue #62 (`# type: ignore`): `grep` finds none in `src`, so it can be closed.
- A per-key TTL, or a size limit and eviction of the live entries of a cache.
- `FileStore` does not flush to the disk (`fsync`).
- `RedisStore` retries a watched transaction without a pause, and reads all its keys to iterate
  (`SSCAN` can return a key twice). Neither was measured.
- `persista.utils.canonical` and `persista.store.predicate` define the same equality twice, one to
  hash and one to compare. The unit tests already state that they agree.
- The tests and the guides were not reviewed line by line.
