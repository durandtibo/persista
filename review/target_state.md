# `persista`: target state and the changes to reach it

This document describes the properties and the design that `persista` should have, then the changes
to make to the current implementation (`main`, `bacdfb3`) to get there. It starts from the
guarantees of the user guides (`docs/docs/uguide/`, the **Properties** tables), the `BaseStore`
docstring and `CLAUDE.md`. It replaces the previous target state, whose changes were merged in the
pull requests #447 to #453.

The architecture is sound and **should not be redesigned**: one store contract implemented once, one
codec protocol, one filter predicate, one SQL store, one async model, and `httpx` transports. The
main gap is that **`persista` has no notion of a stored value that cannot be read**. It surfaces as
whatever the codec raises, so a cache cannot treat it as a miss and can stay broken until someone
deletes the entry by hand. The second gap is that the HTTP cache never hits when a request carries a
header that changes on each call. The rest is small.

Items marked **[verified]** were reproduced by throw-away probes (Python 3.14.10, macOS, local Redis
and PostgreSQL servers; scripts kept outside the repository). Items marked **[reading]** come from
the code. On `main`, ruff, `ty` and `import-linter` pass, and so do the unit, integration and package
tests with both servers (16,486 passed, 22 skipped). Nothing in `src`, `tests` or `docs` was changed.

## 1. Properties

These are the rules that the target must satisfy. Each one should hold **by construction**, in one
place, and not by the discipline of each backend or caller. The last column names the findings of
section 3 where a property does not hold today.

### 1.1 The package

| Property               | Statement                                                                                                                      | Enforced by                                     | Broken by |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------- | --------- |
| One contract           | Changing the backend of a store, and so of a cache or a record store, does not change the calling code.                        | `BaseStore`, one contract test on every backend | F2        |
| Sync and async parity  | Every operation that touches a backend has a sync method and an `a`-prefixed twin with the same arguments, results and errors. | the twin runs the sync method                   |           |
| No silent wrong result | An input or a stored value that cannot be handled raises, or is a documented miss. It is never confused with another one.      | validation where the data enters                | F2        |
| Explicit lifecycle     | A constructor does not connect. A closed object raises `RuntimeError` on every operation, before the arguments are checked.    | the base classes                                |           |
| Keyword options        | Every optional argument that changes a behaviour is keyword-only.                                                              | signatures                                      |           |
| Optional libraries     | Importing a sub-package imports no optional library. A missing or broken one is reported when it is used.                      | `lazy_exports`, fallbacks                       |           |
| Layered                | `utils` ← `store` ← `cache` ← `http`, and `store` ← `record`. No library code imports `testing`.                               | `import-linter`                                 |           |
| Secrets stay private   | No representation, log message or error raised by `persista` shows a password.                                                 | redaction in the server stores                  |           |
| Extend, do not wrap    | Where a library has an extension point, `persista` plugs into it and keeps the interface of the library.                       | `httpx` transports                              |           |
| Small extension        | A new backend implements the sync primitives only. A new codec implements four members and works with every backend.           | the base classes                                |           |
| Small public surface   | A public name has a user outside its module, or is something a user is expected to call.                                       | review                                          | F6        |
| Documented as is       | The guides, the docstrings and the migration page say what the code does.                                                      | doctests, review                                |           |

### 1.2 `persista.store`

| Property             | Statement                                                                                                | Enforced by                 | Broken by |
| -------------------- | -------------------------------------------------------------------------------------------------------- | --------------------------- | --------- |
| Key domain           | A key is a `str`, compared exactly. A backend that accepts fewer keys raises before it writes.           | the base, the backend       |           |
| Value domain         | A value is a `dict`: only a `dict` is written, and only a `dict` is returned.                            | the codec                   | F2        |
| Unreadable is named  | A payload that cannot be turned into a value raises one error, `DecodeError`, which gives its keys.      | the base                    | F1, F2    |
| Round trip           | `get(key)` returns `codec.decode(codec.encode(value))` on every backend.                                 | the store keeps the payload |           |
| Isolation            | Mutating a value given to or returned by a store never changes the stored value.                         | the codec                   |           |
| Atomic conflicts     | `raise`, `skip` and `merge` are atomic against the other writers of the same data.                       | `_update`                   |           |
| Progress             | Writers that conflict wait a short random time before they try again.                                    | the optimistic backends     |           |
| One conflict rule    | Two writes of one key in one call or batch follow `on_conflict`, like two calls.                         | `collect_items`             |           |
| One filter semantics | `filter` compares top-level fields with the types of JSON. A query of a backend only selects candidates. | `matches_filter`            |           |
| Bounded reads        | An iteration holds at most `batch_size` values. A backend that can page its keys does.                   | the backend                 |           |
| Stable iteration     | A key present during a whole iteration is yielded exactly once.                                          | `_iter_batches`             |           |
| Released iteration   | Closing an iterator, sync or async, releases the iterator of the backend at once.                        | the base classes            | F5        |
| Read only            | A read-only store never writes, and every write raises `PermissionError`.                                | the base                    |           |
| Owned data           | A store only reads, counts and clears the data under its own path, table, namespace or file extension.   | the backend                 |           |

### 1.3 `persista.cache`

| Property             | Statement                                                                                                        | Enforced by        | Broken by |
| -------------------- | ---------------------------------------------------------------------------------------------------------------- | ------------------ | --------- |
| Hit or miss          | A hit returns the stored value as the codec reads it back. An absent, expired or **unreadable** entry is a miss. | `Cache`            | F1        |
| Self-healing         | A bad entry affects its own key only, and a recomputation or a purge removes it.                                 | `Cache`            | F1        |
| Reads do not write   | `get`, `contains` and `get_many` never modify the store. A read-only cache serves every read.                    | `Cache`            |           |
| Read only            | On a read-only cache every method that writes, `purge` included, raises `PermissionError`.                       | the store          | F4        |
| No false hit         | Two memoized calls share a key only if their functions have the same name and their arguments equal, same types. | canonical encoding |           |
| Bounded default      | The process-wide default cache does not keep an unbounded number of expired entries.                             | `auto_purge`       |           |
| Housekeeping is mute | Automatic maintenance never makes a write that succeeded raise.                                                  | `Cache`            |           |
| One TTL rule         | `None` never expires, `0` deletes, a negative or `NaN` value raises.                                             | `validate_ttl`     |           |

### 1.4 `persista.http`

| Property       | Statement                                                                                        | Enforced by       | Broken by |
| -------------- | ------------------------------------------------------------------------------------------------ | ----------------- | --------- |
| The client     | Every method and option of the `httpx` client keeps its meaning, with or without retries, cache. | transports        |           |
| Safe retries   | Only idempotent methods are retried by default, never sooner than the server asks.               | `RetryPolicy`     |           |
| Faithful cache | A response from the cache has the URL, status, headers, content and `history` of the server's.   | the raw entry     |           |
| Sound cache    | By default, a cached response is served only for the same method, URL, headers and body.         | `build_cache_key` |           |
| Usable cache   | The caller can name what does not change the answer, so that such a request can still hit.       | `CacheTransport`  | F3        |

### 1.5 `persista.record`

| Property     | Statement                                                                                                      | Enforced by                        | Broken by |
| ------------ | -------------------------------------------------------------------------------------------------------------- | ---------------------------------- | --------- |
| Plain value  | A `Record` is an id and a read-only mapping. It can be compared, hashed, pickled and copied.                   | `Record`                           |           |
| One equality | `==`, filters and id derivation agree. `1`, `"1"` and `True` differ, `1` and `1.0` are equal.                  | `values_equal`, canonical encoding |           |
| Absent value | A field that is absent and a field that is `None` are treated the same way by every filter, sort and analysis. | `is_unordered_value`, predicate    |           |
| Thin layer   | `RecordStore` converts records and delegates to a `BaseStore`, with the same names, properties and conflicts.  | delegation                         | F5        |
| Single pass  | A function reads its records once and keeps only what its result needs.                                        | each function                      |           |

### 1.6 `persista.utils` and `persista.testing`

`utils` is a leaf of the layering. `testing` needs `pytest` and is used by no library code. Every
optional library has `is_<name>_available` and `check_<name>`. All of this holds today.

### 1.7 Not guaranteed

Transactions across calls, iteration order, the cancellation of an async call that already runs, a
single computation on concurrent cache misses, a size limit on the live entries of a cache, fairness
between contending writers, and the rewriting of library errors raised while talking to a backend.
Memoized functions are told apart by name only. The HTTP cache does not interpret `Cache-Control`,
`ETag` or `Vary`. Decoding a `pickle` payload can execute arbitrary code.

## 2. Constraints

1. **Simple and easy to maintain.** A change that adds behaviour must remove code, reuse a shared
   piece, or fix a broken property. No new layer, option or class without a broken property.
2. **Breaking release.** The package is in alpha (`0.0.4a3`). No adapter, alias or deprecation
   period. The migration page lists the changes.
3. **No slower on the sync paths** of the stores (`get`, `get_many`, `set_many`, indexed `filter`).
4. **`CLAUDE.md` applies**: keyword-only options, guarded imports, shared helpers are public and
   tested, one pull request per change.
5. **Used by downstream code, so kept**: `persista.record.analysis`, `persista.record.fake` and
   `persista.testing`, with their import paths.

## 3. What differs today

**F1. One unreadable entry breaks a cache. [verified]** A SQLite cache with `PickleCodec` holds an
instance of a class that is then removed, as after a rename or an upgrade of a library. `get`,
`contains` and `get_or_compute` raise `AttributeError`, **even though the entry has expired**: the
expiry is inside the payload, so it is decoded first. A memoized function therefore fails on every
call until the entry is deleted by hand, `get_many` fails for the whole list, and `purge` raises and
deletes nothing from that point on. The guide documents the `purge` part only.

**F2. A payload that is not a `dict` is returned as a value. [verified]** `JsonCodec.decode` returns
what `json.loads` returns. If another program writes `[1]`, `get` returns the list `[1]` on SQLite,
Redis and PostgreSQL, `RecordStore.get` raises `TypeError: object is not iterable`, and `filter`
returns `{}` on SQLite (the query excludes the row) but raises `AttributeError` on Redis. The type of
the errors of `decode` also depends on the codec and on the payload.

**F3. A header that changes on each call disables the HTTP cache. [verified]** The key contains every
header, which is the safe default. With an `x-request-id` header, three identical `GET` requests
reach the server three times. Tracing libraries add such headers (`traceparent`), and there is no way
to leave one out.

**F4. `purge` succeeds on a read-only cache. [verified]** It returns `0` when nothing has expired,
and raises `PermissionError` only when there is something to delete.

**F5. Async wrappers do not close what they iterate. [verified]** After `aclose` of
`BaseStore.avalues`, the iterator of the backend is still open. `avalues`, and `akeys`,
`aiter_batches` and `avalues` of `RecordStore`, do not use `contextlib.aclosing`, unlike `akeys` and
`aiter_batches` of `BaseStore` **[reading]**.

**F6. Leftovers of the removed HTTP clients. [verified, `grep`]** `validate_max_retries`,
`validate_max_delay` and `normalize_status_codes` are public in `persista.http.retry`, and only
`RetryPolicy` calls them. The clients that shared them were removed by #440.

What is right and must not regress: one public implementation in `BaseStore`; the codec protocol; one
filter predicate on decoded values; atomic conflicts in every persistent backend; keyset iteration in
the SQL and LMDB stores; the canonical encoding of the memoized keys; the raw HTTP cache entry; lazy
optional libraries; redacted secrets; the layering.

## 4. Target design

### 4.1 Architecture (unchanged)

```text
persista.record   Record, filters, sort, analysis, RecordStore ──┐
persista.http     RetryPolicy, httpx transports ──> persista.cache Cache, memoize
                                                                 │
persista.store    BaseStore: checks, codec, conflicts, filter, async   <──┘
                    └─ primitives: InMemory, Null, File, SQLStore(SQLite, DuckDB, Postgres), LMDB, Redis
persista.utils    canonical encoding, hashing, imports, fallbacks
```

### 4.2 One error for what cannot be read (F1, F2)

```python
class DecodeError(ValueError):
    """A stored payload cannot be turned into a value."""

    def __init__(self, keys: list[str]) -> None:
        super().__init__(f"Cannot decode the value of the key(s): {keys}")
        self.keys = keys
```

- `BaseStore` raises it, chained to the error of the codec, from every place that decodes: `get`,
  `get_many`, `filter`, the iterations and the `merge` of a write. No backend changes.
- `keys` holds **every** unreadable key of the batch that was being decoded. They are found only
  after a failure, by decoding the batch again, so a successful read costs nothing more (a `try`
  around a batch of 256 values is not measurable **[verified]**).
- `JsonCodec.decode` and `PickleCodec.decode` check that the result is a `dict`
  (`validate_is_dict`). A custom codec is documented to do the same.
- Only errors of `decode` are wrapped. Errors of a backend are not rewritten.

### 4.3 A cache that heals (F1, F4)

`get` and `aget` catch `DecodeError`, log a warning and return `default`. The recomputation of
`get_or_compute` then overwrites the entry, so no special case is needed there.

`get_many` and `purge` share one reader, which drops the unreadable keys and reads the others again:

```python
def _read(self, keys: list[str]) -> dict[str, dict[str, Any] | None]:
    """Return the entries of the keys that can be decoded."""
    while True:
        try:
            return dict(zip(keys, self._store.get_many(keys), strict=True))
        except DecodeError as error:
            logger.warning(_UNREADABLE_MESSAGE, error.keys, exc_info=True)
            bad = set(error.keys)
            keys = [key for key in keys if key not in bad]
```

`purge` reads batches of `keys()` with this reader, and deletes the expired **and the unreadable**
entries. It returns the number of entries deleted. It starts with `validate_is_writable`, so a
read-only cache always raises. The "an entry stops every purge" limit disappears from the code, the
warning and the guide.

A prototype of 4.2 and 4.3 was run against the whole test suite: 3 tests fail, all of the old purge
behaviour, and the script of F1 returns a miss, recomputes and continues. `purge` reads the keys and
then the values, so it is slower (median of 7, 20,000 live entries, local servers):

| Store      | `main` | prototype |
| ---------- | ------ | --------- |
| in memory  | 10 ms  | 14 ms     |
| SQLite     | 25 ms  | 40 ms     |
| Redis      | 51 ms  | 55 ms     |
| PostgreSQL | 32 ms  | 69 ms     |

This is accepted: an automatic purge runs at most once per as many writes as there are live entries,
so it adds a few microseconds per write. It is not a sync path of a store (constraint 3).

### 4.4 Ignored headers in the HTTP cache (F3)

```python
CacheTransport(transport, cache=cache, ignore_headers=("x-request-id", "traceparent"))
```

- `ignore_headers` is keyword-only, empty by default, case-insensitive, and refuses a single `str`.
  `build_cache_key` takes the same argument. The headers are still sent to the server.
- The name and meaning follow `memoize(ignore=...)`. A `key=` function is not offered: it makes it
  easy to drop `Authorization` by omission and serve the response of one user to another.
- The guide says that ignoring a header that changes the answer gives a wrong hit.

### 4.5 Small corrections (F5, F6)

- `avalues` of `BaseStore`, and `akeys`, `aiter_batches` and `avalues` of `RecordStore`, iterate with
  `contextlib.aclosing`.
- `RetryPolicy` checks `max_retries` and `max_delay` with `coola.validation` (`validate_int`,
  `validate_ge`, `validate_number`, `validate_finite`). `validate_max_retries` and
  `validate_max_delay` are removed, and `normalize_status_codes` becomes private.

## 5. Public API after the change

| Name                                                       | Change                                                 |
| ---------------------------------------------------------- | ------------------------------------------------------ |
| `persista.store.DecodeError`                               | new, a `ValueError`                                    |
| every read of a store                                      | raises `DecodeError` instead of the codec's error      |
| `JsonCodec.decode`, `PickleCodec.decode`                   | refuse a result that is not a `dict`                   |
| `Cache.get`, `get_many`, `contains`, `get_or_compute`      | an unreadable entry is a miss                          |
| `Cache.purge`                                              | also deletes unreadable entries; raises when read-only |
| `CacheTransport`, `AsyncCacheTransport`, `build_cache_key` | new keyword `ignore_headers`                           |
| `persista.http.retry.validate_max_retries`                 | removed                                                |
| `persista.http.retry.validate_max_delay`                   | removed                                                |
| `persista.http.retry.normalize_status_codes`               | private                                                |

Every other name, signature and import path is unchanged. Downstream use of the three names of
`persista.http.retry` was not checked.

## 6. Changes to reach the target state

One branch and one pull request per step, each with its guides, docstrings and migration entry. Step
2 is stacked on step 1. The others are independent.

| Step | Change                                                                             | Breaking        | PR   |
| ---- | ---------------------------------------------------------------------------------- | --------------- | ---- |
| 1    | Add `DecodeError`, and refuse a payload that is not a `dict` (F2).                 | yes             | #456 |
| 2    | An unreadable entry is a miss and is purged; `purge` refuses a read-only (F1, F4). | yes (behaviour) | #457 |
| 3    | Add `ignore_headers` to the cache transports (F3).                                 | no              | #458 |
| 4    | Close the iterators of the async wrappers (F5).                                    | no              | #459 |
| 5    | Remove the unused validators of `persista.http.retry` (F6).                        | yes             | #460 |

## 7. Tests and gates

The conventions of `CLAUDE.md` apply. Every finding that is a bug gets a regression test that fails
on `main`.

- **`DecodeError`**: unit tests of each decoding path, sync and async, with the keys and the chained
  cause; in `tests/integration/store/test_consistency.py`, a corrupt payload written with the raw
  client raises the same error on every persistent backend, for `get`, `get_many`, `filter` and
  `iter_batches`. The row that a SQL query excludes from a `filter` is documented, not tested as an
  error.
- **Cache**: `get`, `contains`, `get_many` and `get_or_compute` of an unreadable entry, expired or
  not; a read does not delete it; `purge` deletes it, counts it and keeps the others; `purge` and
  `apurge` of a read-only cache with nothing to delete raise.
- **HTTP**: two requests that differ by an ignored header share a key, in any case; by another header
  they do not; a `str` raises; an integration test with a real server counts one request.
- **Async wrappers**: after `aclose`, the iterator of a recording store is closed.
- **Coverage**: 100 % of the added and changed lines, without `# pragma: no cover`.
- **Benchmark gate** (`tests/benchmarks/`): the sync paths of the stores are not slower than on
  `main`.

## 8. Decisions for the maintainer

**D1. Should `purge` delete the entries it cannot read?** _Recommended: yes._ A cache owns its store,
and everything in it can be computed again. The cost: a purge by a process with older code, or with
the wrong codec, deletes entries that another one could read. Alternative: keep and skip them, and
accept that they stay until they are overwritten.

**D2. Is a miss right for an unreadable entry, or should the error remain?** _Recommended: a miss with
a warning._ A cache that raises on a bad entry is worse than no cache. A store still raises: it holds
data that cannot be computed again.

**D3. `ignore_headers` or a `key=` function?** _Recommended: `ignore_headers`_, for the reason of 4.4.

**D4. Add a `ttl` to the cache transports?** _Recommended: no._ `default_ttl` of the cache given to
the transport already does it.

**D5. Remove the validators, or keep them as public helpers?** _Recommended: remove._ They have one
caller, and `coola.validation` covers them.

## 9. Considered and not proposed

- **A store outage behind a cache.** An error of the backend still makes `Cache.get`, a memoized call
  or a cached HTTP request fail. Turning every backend error into a miss would hide a wrong password
  or a full disk.
- **An expiry outside the payload.** It would let an expired entry be skipped without decoding it, but
  needs a new primitive or a second value in every backend. 4.3 solves the failure without it.
- **A connection pool for `PostgresStore`.** Its async calls run one at a time on one connection. No
  need has been measured.
- **`Record` refusing metadata keys that are not `str`.** The failure is already loud.
- **Purging in the background**, **an atomic delete-if for `purge`**, **paging the keys of
  `RedisStore`** with `SSCAN`: as in the previous review, the cost exceeds the gain.
- **Merging `persista.utils.canonical` and `persista.store.predicate`**, which define the same
  equality twice: one hashes, one compares, and the unit tests state that they agree.

## 10. Not covered

- New backends, such as Valkey (issue #56). It needs the sync primitives only.
- A per-key TTL, or a size limit and eviction of the live entries of a cache.
- `FileStore` does not flush to the disk (`fsync`). With 4.3, a truncated cache file is now a miss.
- Redis Cluster: the commands on several keys assume one server.
- `set_batches` does not accept an async iterable.
- The tests were run but not reviewed line by line, and downstream use of `persista` was not checked.
