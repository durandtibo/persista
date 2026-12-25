# `persista`: target state and the changes to reach it

This document describes the properties and the design that `persista` should have, then the changes
to make to the current implementation (`main`, `0fde573`) to get there. It starts from the
guarantees of the user guides (`docs/docs/uguide/`, the **Properties** tables), the `BaseStore`
docstring and `CLAUDE.md`. It replaces the previous target state, whose changes were merged in the
pull requests #456 to #460.

The architecture is sound and **should not be redesigned**: one store contract implemented once, one
codec protocol, one filter predicate, one SQL store, one async model, and `httpx` transports. The
main gap is in the cache. **Only a payload that the codec cannot decode counts as a bad entry.** A
`dict` that decodes but is not a cache entry makes `get` raise `KeyError`, makes `get_many` fail for
every key, and stops `purge`, so that automatic purging can silently delete nothing. The fix is one
entry reader instead of five helpers. The other findings are small.

Items marked **[verified]** were reproduced by throw-away probes (Python 3.14.10, macOS, local Redis
and PostgreSQL servers; scripts kept outside the repository). Items marked **[reading]** come from
the code. On `main`, ruff, `ty` and `import-linter` pass, and so do the tests with both servers
(16,713 passed, 79 skipped). Nothing in `src`, `tests` or `docs` was changed.

## 1. Properties

These are the rules that the target must satisfy. Each one should hold **by construction**, in one
place, and not by the discipline of each backend or caller. The last column names the findings of
section 3 where a property does not hold today.

### 1.1 The package

| Property               | Statement                                                                                                                      | Enforced by                                     | Broken by |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------- | --------- |
| One contract           | Changing the backend of a store, and so of a cache or a record store, does not change the calling code.                        | `BaseStore`, one contract test on every backend |           |
| Sync and async parity  | Every operation that touches a backend has a sync method and an `a`-prefixed twin with the same arguments, results and errors. | the twin runs the sync method                   |           |
| No silent wrong result | An input or a stored value that cannot be handled raises, or is a documented miss. It is never confused with another one.      | validation where the data enters                | F1, F4    |
| Explicit lifecycle     | A constructor does not connect. A closed object raises `RuntimeError` on every operation, before the arguments are checked.    | the base classes                                |           |
| Keyword options        | Every optional argument that changes a behaviour is keyword-only.                                                              | signatures                                      |           |
| Optional libraries     | Importing a sub-package imports no optional library. A missing or broken one is reported when it is used.                      | `lazy_exports`, fallbacks                       |           |
| Layered                | `utils` ← `store` ← `cache` ← `http`, and `store` ← `record`. No library code imports `testing`.                               | `import-linter`                                 |           |
| Secrets stay private   | No representation, log message or error raised by `persista` shows a password.                                                 | redaction in the server stores                  |           |
| Extend, do not wrap    | Where a library has an extension point, `persista` plugs into it and keeps the interface of the library.                       | `httpx` transports                              |           |
| Small extension        | A new backend implements the sync primitives only. A new codec implements four members and works with every backend.           | the base classes                                |           |
| Small public surface   | A public name has a user outside its module, or is something a user is expected to call.                                       | review                                          | F7        |
| Documented as is       | The guides, the docstrings, the reference pages and the README say what the code does.                                         | doctests, `test_docs.py`, review                | F8        |

### 1.2 `persista.store`

| Property             | Statement                                                                                                | Enforced by                 | Broken by |
| -------------------- | -------------------------------------------------------------------------------------------------------- | --------------------------- | --------- |
| Key domain           | A key is a `str`, compared exactly. A backend that accepts fewer keys raises before it writes.           | the base, the backend       |           |
| Value domain         | A value is a `dict` that the codec can encode.                                                           | the codec                   |           |
| Unreadable is named  | A payload that cannot be turned into a value raises `DecodeError`, which gives its keys.                 | the base                    |           |
| Round trip           | `get(key)` returns `codec.decode(codec.encode(value))` on every backend.                                 | the store keeps the payload |           |
| Isolation            | Mutating a value given to or returned by a store never changes the stored value.                         | the codec                   |           |
| Atomic conflicts     | `raise`, `skip` and `merge` are atomic against the other writers of the same data.                       | `_update`                   |           |
| Progress             | Writers that conflict wait a short random time before they try again.                                    | the optimistic backends     |           |
| One conflict rule    | Two writes of one key in one call or batch follow `on_conflict`, like two calls.                         | `collect_items`             |           |
| One filter semantics | `filter` compares top-level fields with the types of JSON. A query of a backend only selects candidates. | `matches_filter`            |           |
| Bounded reads        | An iteration holds at most `batch_size` values. A backend that can page its keys does.                   | the backend                 |           |
| Stable iteration     | A key present during a whole iteration is yielded exactly once.                                          | `_iter_batches`             |           |
| Released iteration   | Closing an iterator, sync or async, releases the iterator of the backend at once.                        | the base classes            |           |
| Read only            | A read-only store never writes, and every write raises `PermissionError` before it checks its arguments. | the base                    |           |
| Owned data           | A store only reads, counts and clears the data under its own path, table, namespace or file extension.   | the backend                 |           |

### 1.3 `persista.cache`

| Property             | Statement                                                                                                            | Enforced by        | Broken by |
| -------------------- | -------------------------------------------------------------------------------------------------------------------- | ------------------ | --------- |
| Hit or miss          | A hit returns the stored value as the codec reads it back. Anything that is not a live cache entry is a miss.        | one entry reader   | F1        |
| Self-healing         | A bad entry affects its own key only, and a recomputation or a purge removes it.                                     | one entry reader   | F1        |
| Reads do not write   | `get`, `contains` and `get_many` never modify the store. A read-only cache serves every read.                        | `Cache`            |           |
| Read only            | On a read-only cache every method that writes raises `PermissionError` before it checks its arguments, like a store. | the store checks   | F3        |
| No false hit         | Two memoized calls share a key only if their functions have the same name and their arguments equal, same types.     | canonical encoding |           |
| Bounded default      | The process-wide default cache does not keep an unbounded number of expired entries.                                 | `auto_purge`       | F1        |
| Housekeeping is mute | Automatic maintenance never makes a write that succeeded raise.                                                      | `Cache`            |           |
| One TTL rule         | `None` never expires, `0` deletes, a negative or `NaN` value raises.                                                 | `validate_ttl`     |           |

### 1.4 `persista.http`

| Property       | Statement                                                                                        | Enforced by       | Broken by |
| -------------- | ------------------------------------------------------------------------------------------------ | ----------------- | --------- |
| The client     | Every method and option of the `httpx` client keeps its meaning, with or without retries, cache. | transports        |           |
| Safe retries   | Only idempotent methods are retried by default, never sooner than the server asks.               | `RetryPolicy`     |           |
| Valid policy   | A retry policy that was built is valid, and stays so.                                            | `RetryPolicy`     | F5        |
| Faithful cache | A response from the cache has the URL, status, headers, content and `history` of the server's.   | the raw entry     |           |
| Sound cache    | By default, a cached response is served only for the same method, URL, headers and body.         | `build_cache_key` |           |
| Allowed cache  | A response with `Set-Cookie`, or that the server says not to store (`no-store`), is not stored.  | the transports    | F6        |
| Usable cache   | The caller can name the headers that do not change the answer, so that such a request can hit.   | `CacheTransport`  |           |
| Self-healing   | An entry that is not a response is a miss, and the answer of the server replaces it.             | the transports    | F2        |

### 1.5 `persista.record`

| Property     | Statement                                                                                                     | Enforced by                        | Broken by |
| ------------ | ------------------------------------------------------------------------------------------------------------- | ---------------------------------- | --------- |
| Plain value  | A `Record` is a `str` id and a read-only mapping. It can be compared, hashed, pickled and copied.             | `Record`                           | F4        |
| One equality | `==`, filters and id derivation agree. `1`, `"1"` and `True` differ, `1` and `1.0` are equal.                 | `values_equal`, canonical encoding |           |
| Absent value | A field that is absent and a field that is `None` are treated the same way by every filter and sort.          | `is_unordered_value`, predicate    |           |
| Thin layer   | `RecordStore` converts records and delegates to a `BaseStore`, with the same names, properties and conflicts. | delegation                         |           |
| Single pass  | A function reads its records once and keeps only what its result needs.                                       | each function                      |           |

### 1.6 `persista.utils` and `persista.testing`

`utils` is a leaf of the layering. `testing` needs `pytest` and is used by no library code. Every
optional library has `is_<name>_available` and `check_<name>`. All of this holds today.

### 1.7 Not guaranteed

Transactions across calls, iteration order, the cancellation of an async call that already runs, a
single computation on concurrent cache misses, a size limit on the live entries of a cache, fairness
between contending writers, and the rewriting of library errors raised while talking to a backend.
Memoized functions are told apart by name only. The HTTP cache is not an RFC 9111 cache: it does not
interpret `max-age`, `ETag` or `Vary`. Decoding a `pickle` payload can execute arbitrary code.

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

**F1. A `dict` that is not a cache entry breaks the cache. [verified]** A cache wraps each value in
`{"value": ..., "expires_at": ...}`, and reads `entry["expires_at"]` without looking at the shape
(`Cache._is_expired`). With `{"name": "x"}` under one key, written by another program, by a store
used directly, or by a version of `persista` with another entry format:

| Call                                     | Result on `main`                                          |
| ---------------------------------------- | --------------------------------------------------------- |
| `get`, `contains`, `get_or_compute`      | `KeyError: 'expires_at'` (`TypeError` for a wrong expiry) |
| `get_many` of that key and of a good one | `KeyError`: the good keys are lost too                    |
| `purge`                                  | raises, on every call                                     |
| `auto_purge` after 3,000 expired writes  | 3,001 entries remain: nothing is deleted, only a warning  |

The last row is for a bad key that sorts first. A bad key that sorts later lets the earlier batches
be purged, and blocks the rest.

**F2. The same for the HTTP cache. [verified]** A live entry that is not a response makes the request
raise `KeyError: 'status_code'` until the entry expires, which with the default `default_ttl=None` is
never.

**F3. A read-only cache checks `ttl` before it refuses the write. [verified]** `set("a", 1, ttl=-1)`
and `aset` raise `ValueError`, while an unencodable value raises `PermissionError`. A store and
`purge` refuse first.

**F4. A record keeps a subclass of `str` as its id. [verified]** `RecordStore.get(Id.A)`, with a
`str` enum, returns a record whose `id` is an `Id`, and `get_many([Id.A])` one whose `id` is a `str`.
The stores convert such keys (`validate_key`); `Record` does not.

**F5. A retry policy can be made invalid after it is built. [verified]** `RetryPolicy` checks its
arguments, then exposes them as plain attributes. `policy.max_retries = -5` is accepted, and one
default policy object serves every request of a transport.

**F6. The HTTP cache stores a `Cache-Control: no-store` response. [verified]** With a persistent
store and no TTL, a response that the server forbids to store is written to disk and served forever.
`Set-Cookie` responses are already refused, so the transport has the place for this rule.

**F7. Transport internals are public. [verified, `grep`]** `is_cacheable_request`,
`is_cacheable_response`, `normalize_header_names`, `read_raw_body`, `aread_raw_body`,
`response_to_entry`, `entry_to_response`, `plan_retry` and `validate_memoize_options` have no user
outside their own module, and a user of the transports does not need them. They freeze the entry
format and the structure of the transports as API.

**F8. Documentation that is out of date or missing. [verified]**

- The docstring of `persista.store.types` says that it provides "the abstract base class".
- The README and the home page offer "HTTP fetch utilities": the clients were removed.
- `pip install persista[redis,httpx]` in the README fails in `zsh` without quotes.
- The reference pages have no entry for `persista.record.fake`, `persista.utils.url`, and
  `persista.store.codec`, `predicate`, `sql`, `types` and `validation`, although the guides or a
  custom backend or codec use them.

What is right and must not regress: one public implementation in `BaseStore`; the codec protocol and
`DecodeError`; one filter predicate on decoded values, with the same results on the seven persistent
and in-memory backends **[verified]**; atomic conflicts in every persistent backend; keyset iteration
in the SQL and LMDB stores; the canonical encoding of the memoized keys; the raw HTTP cache entry;
lazy optional libraries; redacted secrets; the layering.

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

### 4.2 One entry reader (F1)

Today the meaning of an entry is spread over `get`, `aget`, `_is_expired`, `_select_stale`,
`_count_live` and `_select_hits`. In the target it is in one function, which splits what was read
into the hits and the keys to purge:

```python
def _sort_entries(
    self, keys: list[str], entries: list[dict[str, Any] | None], stale: list[str]
) -> tuple[dict[str, Any], list[str]]:
    """Split the entries of the keys into hits and keys to purge."""
    hits: dict[str, Any] = {}
    malformed: list[str] = []
    now = time.time()
    for key, entry in zip(keys, entries, strict=True):
        match entry:
            case None:
                pass
            case {"value": value, "expires_at": None}:
                hits[key] = value
            case {"value": value, "expires_at": float() | int() as expires_at}:
                if now > expires_at:
                    stale.append(key)
                else:
                    hits[key] = value
            case _:
                malformed.append(key)
    if malformed:
        logger.warning(_UNREADABLE_MESSAGE, malformed)
        stale.extend(malformed)
    return hits, stale
```

- `_read` and `_aread` drop the keys of a `DecodeError`, add them to `stale`, read the others again
  and return `_sort_entries(...)`.
- `get_many` is `_read(keys)[0]`. `purge` deletes `_read(batch)[1]` and counts `len(hits)` as the
  survivors.
- `get` and `aget` keep `store.get`, the fast path of the store, and pass the one entry to
  `_sort_entries`.
- A miss is one rule for absent, expired, undecodable and malformed entries.

### 4.3 The HTTP cache (F2, F6)

- Building the response from an entry that is not a response (`KeyError`, `TypeError`,
  `ValueError`) is logged and is a miss. The response of the server then overwrites the entry. This
  is in one helper of `cache_transport`, used by both transports.
- A response whose `Cache-Control` header has the `no-store` directive (case-insensitive) is not
  cached. No other directive is interpreted.

### 4.4 Small corrections (F3, F4, F5)

- `Cache.set`, `aset`, `set_many` and `aset_many` start with `validate_is_writable` instead of
  `validate_is_open`. `get_or_compute` on a read-only cache still computes without writing.
- `Record.__post_init__` stores `str.__str__(self.id)`, so every path gives a plain `str`.
- `RetryPolicy` becomes a `@dataclass(frozen=True, kw_only=True)`. `__post_init__` validates and
  normalizes, and replaces `__init__`. The `__repr__` with sorted collections stays.

### 4.5 Public surface and documentation (F7, F8)

- The names of F7 take a leading underscore and leave `__all__`. The migration guide, which names
  `validate_memoize_options`, is updated. `build_cache_key` (to delete one
  entry), `parse_retry_after`, `CACHE_EXTENSION`, `RETRY_EXTENSION` and `build_key_function` stay
  public.
- Fix the docstring, the README and the home page, and add the missing modules to the reference
  pages.

## 5. Public API after the change

| Name                                                  | Change                                                         |
| ----------------------------------------------------- | -------------------------------------------------------------- |
| `Cache.get`, `get_many`, `contains`, `get_or_compute` | a `dict` that is not a cache entry is a miss                   |
| `Cache.purge`, `apurge`                               | also delete and count the entries that are not cache entries   |
| `Cache.set`, `set_many` and twins                     | a read-only cache raises `PermissionError` before other errors |
| `CacheTransport`, `AsyncCacheTransport`               | a bad entry is a miss; `no-store` responses are not cached     |
| `Record.id`                                           | always a plain `str`                                           |
| `RetryPolicy`                                         | frozen; same constructor; compares by value                    |
| the eight transport helpers of F7                     | private                                                        |
| `persista.cache.memoize.validate_memoize_options`     | private                                                        |

Every other name, signature and import path is unchanged. Downstream use of the names that become
private was not checked.

## 6. Evidence: a prototype of the entry reader

The reader of 4.2 was written in a throw-away worktree of `0fde573` and run against the unit and
integration tests with both servers.

- **Size**: the change to `cache/cache.py` removes 127 lines and adds 48.
- **Tests**: 16,702 pass and 11 fail. All 11 call a private helper that is removed or reshaped
  (`_is_expired`, `_select_hits`, `_select_stale`, `_count_live`, `_read`, `_drop_unreadable`). No
  test of a public behaviour fails.
- **F1**: `purge` succeeds and deletes the bad entry with the 600 expired ones. With `auto_purge`,
  950 entries remain after the 3,000 writes, instead of 3,001 **[verified]**.

Speed (median of 7, 20,000 live entries, `PickleCodec`, local servers), for a first version in which
`get` also went through `get_many`:

| Store      | `get_many` of 1,000 keys, `main` → prototype | `purge`, `main` → prototype |
| ---------- | -------------------------------------------- | --------------------------- |
| in memory  | 0.65 → 0.71 ms                               | 15 → 15 ms                  |
| SQLite     | 1.44 → 1.49 ms                               | 36 → 33 ms                  |
| Redis      | 1.48 → 1.37 ms                               | 45 → 39 ms                  |
| PostgreSQL | 3.64 → 2.83 ms                               | 55 → 52 ms                  |

These are within the noise of one run. That first `get` doubled on an in-memory store (0.9 to
1.7 µs), so the design keeps `store.get`. With it, `Cache.get` of an in-memory store takes 1.30 µs
instead of 0.86 µs (best of 7). The cost is the `match` and the small `dict` of one entry, and is
accepted: it is not a sync path of a store (constraint 3), and it is about 1% or less of a
`get` on Redis or PostgreSQL. The variant was timed only, and the full test run used the first version.

## 7. Changes to reach the target state

One branch and one pull request per step, each with its guides, docstrings and migration entry. The
steps are independent, except that step 2 is stacked on step 1 and step 5 on step 2.

| Step | Change                                                                                          | Breaking        |
| ---- | ----------------------------------------------------------------------------------------------- | --------------- |
| 1    | Read the cache entries in one place; a malformed entry is a miss and is purged (F1).            | yes (behaviour) |
| 2    | Treat a bad HTTP entry as a miss (F2), and do not cache `no-store` responses (F6).              | yes (behaviour) |
| 3    | Refuse the write of a read-only cache first (F3), and store the id of a record as a `str` (F4). | yes (errors)    |
| 4    | Make `RetryPolicy` a frozen dataclass (F5).                                                     | yes             |
| 5    | Make the transport and memoize helpers private (F7).                                            | yes             |
| 6    | Fix the README, the home page, the docstring and the reference pages (F8).                      | no              |

Steps 1 and 2 are the ones that matter. The others can wait for any release before 1.0.

## 8. Tests and gates

The conventions of `CLAUDE.md` apply. Every finding that is a bug gets a regression test that fails
on `main`.

- **Entry reader**: unit tests of `_sort_entries` for each shape (live, never expires, expired,
  missing key, missing `value`, wrong type of `expires_at`), with the whole result as a literal.
- **Cache**: `get`, `contains`, `get_many` and `get_or_compute` of a malformed entry, sync and async;
  a read does not delete it; `purge` and `apurge` delete and count it; an automatic purge with a
  malformed key that sorts first still deletes the expired entries.
- **HTTP**: a bad entry is fetched again and replaced, sync and async; `no-store`, alone, in upper
  case and among other directives, is not cached; an integration test with a real server counts two
  requests.
- **Read only, record id, retry policy**: the error type of each cache write with a bad `ttl`; a
  `str` enum id; assignment to a field of a policy raises.
- **Docs**: a test in `tests/integration/test_docs.py` that every public module of the guides has a
  reference entry.
- **Coverage**: 100 % of the added and changed lines, without `# pragma: no cover`.
- **Benchmark gate** (`tests/benchmarks/`): the sync paths of the stores are not slower than on
  `main`.

## 9. Decisions for the maintainer

**D1. Should `purge` delete a `dict` that is not a cache entry?** _Recommended: yes._ A cache owns its
store, `clear` already deletes everything, and `purge` already deletes what it cannot decode. The
cost: a cache that is wrongly given a store with other data loses that data on a purge, where today
it raises. Alternative: a miss that `purge` keeps, and accept that it stays until overwritten.

**D2. Add a marker or a version to the entry format?** _Recommended: no._ The shape check detects
every case seen here. A marker makes every stored entry unreadable once, for no current need.

**D3. Honor `no-store`, or document that no directive is read?** _Recommended: honor it._ It is one
condition, and the only directive that is about storing secrets rather than freshness.

**D4. Make the helpers of F7 private, or keep them as an extension point?** _Recommended: private._
Nothing in the guides builds on them, and a subclass of a transport is not a documented use. It is
easier to publish a name later than to remove it after 1.0.

## 10. Considered and not proposed

- **Checking in `BaseStore` that a custom codec returns a `dict`.** A codec that returns a list is
  returned as such **[verified]**, but the `Codec` protocol forbids it, and both built-in codecs
  check.
- **A store outage behind a cache.** An error of the backend still makes `Cache.get`, a memoized call
  or a cached HTTP request fail. Turning every backend error into a miss would hide a wrong password
  or a full disk.
- **An expiry outside the payload.** It needs a new primitive or a second value in every backend.
- **A connection pool for `PostgresStore`.** No need has been measured.
- **Refusing to close the default cache.** It is documented, and a special case in `Cache` costs more.
- **Purging in the background**, **an atomic delete-if for `purge`**, **paging the keys of
  `RedisStore`** with `SSCAN`: the cost exceeds the gain.
- **Merging `persista.utils.canonical` and `persista.store.predicate`**, which define the same
  equality twice: one hashes, one compares, and the unit tests state that they agree.

## 11. Not covered

- New backends, such as Valkey (issue #56). It needs the sync primitives only.
- A per-key TTL, or a size limit and eviction of the live entries of a cache.
- A method that deletes one memoized result. It is possible today with `build_key_function`, but is
  not a one-liner.
- `set_batches` does not accept an async iterable.
- `FileStore` does not flush to the disk (`fsync`), and a crash can leave a temporary file that
  `clear` does not remove **[reading]**. A truncated cache file is a miss.
- Redis Cluster, and the use of an open store after a `fork`.
- The source was read in full; the tests were run but not reviewed line by line, and downstream use
  of `persista` was not checked.
