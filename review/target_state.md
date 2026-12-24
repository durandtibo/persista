# `persista`: target state and the changes to reach it

This document describes the properties and the design that `persista` should have, then the changes
to make to the current implementation (`main`, `da33c76`) to get there. It starts from the
guarantees of the user guides (`docs/docs/uguide/`, the **Properties** tables), the `BaseStore`
docstring and `CLAUDE.md`. It replaces the previous target state, whose changes were merged in the pull
requests #436 to #443, then #445.

The architecture is sound and **should not be redesigned**: one store contract implemented once, one
codec protocol, one filter predicate, one SQL store, one async model, and `httpx` transports. What is
left is small: **one data-loss bug in `FileStore`, two places where a failure or contention is handled
badly (the automatic purge, the Redis retries), a few inconsistencies of the thin layers, and guides
that contradict the code**. Breaking changes are accepted, and the future state is more important
than the past one.

Items marked **[verified]** were reproduced by throw-away probes (Python 3.14.10, macOS, a local
Redis and PostgreSQL server; scripts kept outside the repository). Items marked **[reading]** come
from the code. On `main`, ruff, `ty` and `import-linter` pass, and so do the unit, integration and
package tests with both servers (16,425 passed, 22 skipped). Nothing in `src`, `tests` or `docs` was
changed.

## 1. Properties

These are the rules that the target must satisfy. Each one should hold **by construction**, in one
place, and not by the discipline of each backend or caller. The last column names the findings of
section 3 where a property does not hold today.

### 1.1 The package

| Property               | Statement                                                                                                                      | Enforced by                                     | Broken by |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------- | --------- |
| One contract           | Changing the backend of a store, and so of a cache or a record store, does not change the calling code.                        | `BaseStore`, one contract test on every backend |           |
| Sync and async parity  | Every operation that touches a backend has a sync method and an `a`-prefixed twin with the same arguments, results and errors. | the twin runs the sync method                   |           |
| No silent wrong result | An input that cannot be handled raises, and is not confused with another input.                                                | validation where the input enters               | F4        |
| Explicit lifecycle     | A constructor does not connect. A closed object raises `RuntimeError` on every operation, before the arguments are checked.    | the base classes                                |           |
| Keyword options        | Every optional argument that changes a behaviour is keyword-only.                                                              | signatures                                      |           |
| Optional libraries     | Importing a sub-package imports no optional library. A missing or broken one is reported when it is used.                      | `lazy_exports`, fallbacks                       |           |
| Layered                | `utils` ← `store` ← `cache` ← `http`, and `store` ← `record`. No library code imports `testing`.                               | `import-linter`                                 |           |
| Secrets stay private   | No representation, log message or error raised by `persista` shows a password.                                                 | redaction in the server stores                  |           |
| Extend, do not wrap    | Where a library has an extension point, `persista` plugs into it and keeps the interface of the library.                       | `httpx` transports                              |           |
| Small extension        | A new backend implements the sync primitives only. A new codec implements four members and works with every backend.           | the base classes                                |           |
| Documented as is       | The guides, the docstrings and the migration page say what the code does.                                                      | doctests, review                                | F8        |

### 1.2 `persista.store`

| Property             | Statement                                                                                                           | Enforced by                 | Broken by |
| -------------------- | ------------------------------------------------------------------------------------------------------------------- | --------------------------- | --------- |
| Key domain           | A key is a `str`, compared exactly. A backend that accepts fewer keys raises before it writes.                      | the base, the backend       |           |
| Value domain         | A value is a `dict` that the codec of the store can encode.                                                         | the codec                   |           |
| Round trip           | `get(key)` returns `codec.decode(codec.encode(value))` on every backend.                                            | the store keeps the payload |           |
| Isolation            | Mutating a value given to or returned by a store never changes the stored value.                                    | the codec                   |           |
| Atomic conflicts     | `raise`, `skip` and `merge` are atomic against the other writers of the same data.                                  | `_update`                   |           |
| Progress             | Writers that conflict wait a short random time before they try again, so contention does not multiply the requests. | the optimistic backends     | F2        |
| One conflict rule    | Two writes of one key in one call or batch follow `on_conflict`, like two calls.                                    | `collect_items`             |           |
| One filter semantics | `filter` compares top-level fields with the types of JSON. A query of a backend only selects candidates.            | `matches_filter`            |           |
| Bounded reads        | An iteration holds at most `batch_size` values. A backend that can page its keys does.                              | the backend                 |           |
| Stable iteration     | A key present during a whole iteration is yielded exactly once.                                                     | `_iter_batches`             |           |
| Read only            | A read-only store never writes, and every write raises `PermissionError`.                                           | the base                    |           |
| Owned data           | A store only reads, counts and clears the data under its own path, table, namespace **or file extension**.          | the backend                 | F1        |

### 1.3 `persista.cache`

| Property             | Statement                                                                                                        | Enforced by        | Broken by |
| -------------------- | ---------------------------------------------------------------------------------------------------------------- | ------------------ | --------- |
| Hit or miss          | A hit returns the stored value as the codec reads it back. An expired or absent key is a miss.                   | `Cache`            |           |
| Reads do not write   | `get`, `contains` and `get_many` never modify the store. A read-only cache serves every read.                    | `Cache`            |           |
| No false hit         | Two memoized calls share a key only if their functions have the same name and their arguments equal, same types. | canonical encoding |           |
| Bounded default      | The process-wide default cache does not keep an unbounded number of expired entries.                             | `auto_purge`       | F3        |
| Housekeeping is mute | Automatic maintenance never makes a write that succeeded raise.                                                  | `Cache`            | F3        |
| One TTL rule         | `None` never expires, `0` deletes, a negative or `NaN` value raises.                                             | `validate_ttl`     |           |

### 1.4 `persista.http`

| Property       | Statement                                                                                        | Enforced by       |
| -------------- | ------------------------------------------------------------------------------------------------ | ----------------- |
| The client     | Every method and option of the `httpx` client keeps its meaning, with or without retries, cache. | transports        |
| Safe retries   | Only idempotent methods are retried by default, never sooner than the server asks.               | `RetryPolicy`     |
| Faithful cache | A response from the cache has the URL, status, headers, content and `history` of the server's.   | the raw entry     |
| Sound cache    | A cached response is served only for a request with the same method, URL, headers and body.      | `build_cache_key` |

All four hold today.

### 1.5 `persista.record`

| Property     | Statement                                                                                                      | Enforced by                        | Broken by |
| ------------ | -------------------------------------------------------------------------------------------------------------- | ---------------------------------- | --------- |
| Plain value  | A `Record` is an id and a read-only mapping. It can be compared, hashed, pickled and copied.                   | `Record`                           |           |
| One equality | `==`, filters and id derivation agree. `1`, `"1"` and `True` differ, `1` and `1.0` are equal.                  | `values_equal`, canonical encoding |           |
| Absent value | A field that is absent and a field that is `None` are treated the same way by every filter, sort and analysis. | `is_unordered_value`, predicate    |           |
| Thin layer   | `RecordStore` converts records and delegates to a `BaseStore`, with the same names, properties and conflicts.  | delegation                         | F5        |
| Single pass  | A function reads its records once and keeps only what its result needs.                                        | each function                      | F6        |

### 1.6 `persista.utils` and `persista.testing`

`utils` is a leaf of the layering. `testing` needs `pytest` and is used by no library code. Every
optional library has `is_<name>_available` and `check_<name>`. All of this holds today.

### 1.7 Not guaranteed

Transactions across calls, iteration order, the cancellation of an async call that already runs, a
single computation on concurrent cache misses, a size limit on the live entries of a cache, fairness
between contending writers, and the rewriting of library errors. Memoized functions are told apart by
name only. Decoding a `pickle` payload can execute arbitrary code.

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

| #   | Finding                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | Status                         |
| --- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------ |
| F1  | **A `FileStore` can read and delete the files of another codec.** With codecs named `gz` and `tar.gz` on one directory, the `gz` store lists `k.tar.gz` as the key `k.tar`, and its `clear` deletes it: the `tar.gz` store is then empty. Only the endings `.json`, `.pkl`, `.tmp` and `.lock` are refused. The guide says that such stores ignore each other.                                                                                                                                                                | [verified]                     |
| F2  | **Contended Redis writes repeat at once.** `_update` runs again without a pause after a `WatchError`. 200 `merge` per thread into one key: 1.6 attempts per merge with 2 threads, 4.4 with 8, 11.6 with 32 (6,400 merges in 83 s). `PostgresStore` already pauses.                                                                                                                                                                                                                                                            | [verified]                     |
| F3  | **One entry that cannot be decoded stops every purge.** `purge` raises `UnpicklingError` and deletes nothing from there on. With `auto_purge`, which the default cache uses, the write that triggered it raises although its entries are stored, and the expired entries are never removed. `purge` also reads 32 entries at a time: reading 20,000 Redis entries takes 59 to 76 ms, and 29 ms with 256.                                                                                                                      | [verified]                     |
| F4  | **`filter_by_metadata_values(records, key, "abc")` returns the records whose value is `"a"`, `"b"` or `"c"`**, not `"abc"`. The stores refuse a single `str` where a list of keys is expected.                                                                                                                                                                                                                                                                                                                                | [verified]                     |
| F5  | **`RecordStore` is not quite the thin layer.** It has no `read_only`, unlike a store and a cache, and `set_batches`/`aset_batches` repeat the validation, batching and conflict resolution of `BaseStore.set_batches`.                                                                                                                                                                                                                                                                                                        | [verified], [reading]          |
| F6  | **`find_orphan_references` keeps every record**, with its metadata, to make two passes. It only needs the ids and the references.                                                                                                                                                                                                                                                                                                                                                                                             | [reading]                      |
| F7  | **Dead code.** `RetryPolicy.replace` has no caller in `src`: it served the per-call `max_retries` of the clients removed by #440. Only its tests use it.                                                                                                                                                                                                                                                                                                                                                                      | [verified] (`grep`)            |
| F8  | **The documentation contradicts the code.** `store.md`, `README.md` and `docs/docs/index.md` say that a driver is imported when a store is opened; `from persista.store import RedisStore` imports `redis` (`package.md` is right). `migration.md` tells both to drop a PostgreSQL GIN index and to create one for integer filters. A sentence of the Redis section of `store.md` is broken ("with the sync and the client of `redis-py`"). The `persista.testing` docstring announces equality checks that it does not have. | [verified] (import), [reading] |
| F9  | **`with get_cache(): ...` closes the shared default cache**, and every function decorated with `cached` then raises `RuntimeError`. This follows from the lifecycle rule, but nothing says so.                                                                                                                                                                                                                                                                                                                                | [verified]                     |

What is right and must not regress: one public implementation in `BaseStore`; the codec protocol; one
filter predicate on decoded values; atomic conflicts in every persistent backend; keyset iteration in
the SQL and LMDB stores; iteration and `filter` over keys with NUL characters in SQLite and DuckDB
(probed); the canonical encoding of the memoized keys; the raw HTTP cache entry; lazy optional
libraries; redacted secrets; the layering.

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

### 4.2 `FileStore`: one extension per codec (F1)

The extension of a file is what follows the **last** dot, so no name of a codec can end with the
extension of another one:

```python
# Names whose extension is taken: pickle files, temporary files and the lock file.
_RESERVED_NAMES = frozenset({"lock", "pkl", "tmp"})


def _file_extension(name: str) -> str:
    if name == "pickle":
        return ".pkl"
    if "." in name or name in _RESERVED_NAMES:
        ...  # raise ValueError
    return f".{name}"
```

This replaces the suffix list with a shorter rule. `validate_codec` does not change: the other stores
accept a dot. A `FileStore` codec with a dot in its name must be renamed (decision D1).

### 4.3 One retry pause for the optimistic backends (F2)

`_retry_delay` of `postgres.py` becomes `persista.store.retry.retry_delay`, public, with its own
tests. `RedisStore._update` sleeps `retry_delay(attempt)` after a `WatchError`. The first attempt, and
so every write without contention, is unchanged. Measured with this pause (one run each, no network
latency):

| Threads | Attempts per merge (today → paused) | Time (today → paused) |
| ------- | ----------------------------------- | --------------------- |
| 2       | 1.6 → 1.0                           | 0.1 s → 0.2 s         |
| 8       | 4.4 → 1.3                           | 2.7 s → 0.9 s         |
| 32      | 11.6 → 5.6                          | 83 s → 45 s           |

The retries stay unbounded, as in `PostgresStore`.

### 4.4 Cache: purging never breaks a write (F3, F9)

- The automatic purge, sync and async, catches `Exception` and logs a warning with `exc_info=True`.
  The write returns normally. An explicit `purge`/`apurge` still raises.
- `purge` and `apurge` read with `batch_size=256`, like the other scans.
- The guide and the docstring of `get_cache` say that the default cache is shared and must not be
  closed, for example by `with get_cache()`. No special case in the code (decision D4).

A bad entry still stops a purge at that point: it is removed by `delete`, `clear` or an overwrite, and
the warning says so.

### 4.5 Thin record layer (F4, F5, F6)

- `filter_by_metadata_values` raises `TypeError` for a `str` or `bytes` given as `values`.
- `RecordStore.read_only` returns `self._store.read_only`.
- `set_batches` delegates, and `aset_batches` likewise. The repeated logic disappears, and records
  and stores cannot drift apart:

  ```python
  def set_batches(self, records, *, batch_size=32, on_conflict="overwrite"):
      self._store.set_batches(
          ((record.id, self._to_value(record)) for record in records),
          batch_size=batch_size,
          on_conflict=on_conflict,
      )
  ```

- `find_orphan_references` makes one pass, with the same result and errors:

  ```python
  ids, references = set(), []
  for record in records:
      ids.add(record.id)
      if (reference := record.metadata.get(reference_key)) is not None:
          references.append((record.id, reference))
  return [record_id for record_id, reference in references if reference not in ids]
  ```

### 4.6 Less code and correct guides (F7, F8)

- Remove `RetryPolicy.replace` and its tests.
- Fix the four statements of F8. State once, in `package.md`, when a driver is imported, and link to
  it from the other pages.
- Delete `reviews/persista-review.md`: it reviews classes that no longer exist, and `review/` holds
  the current review (decision D5).

## 5. Public API after the change

| Name                                        | Change                                       |
| ------------------------------------------- | -------------------------------------------- |
| `persista.store.retry.retry_delay`          | new, moved from a private function           |
| `persista.record.store.RecordStore`         | new property `read_only`                     |
| `persista.record.filter_by_metadata_values` | `TypeError` for a `str` or `bytes` of values |
| `FileStore(codec=...)`                      | `ValueError` for a codec name with a dot     |
| `persista.http.retry.RetryPolicy.replace`   | removed                                      |

Every other name, signature and import path is unchanged.

## 6. Changes to reach the target state

One branch and one pull request per step, each with its guides, docstrings and migration entry. The
order puts the data loss first, and keeps every step releasable.

| Step | Change                                                                    | Breaking        | PR   |
| ---- | ------------------------------------------------------------------------- | --------------- | ---- |
| 1    | `FileStore` refuses a codec name with a dot (F1).                         | yes             | #447 |
| 2    | Fix the guides and docstrings, delete the stale review (F8, F9).          | no              | #448 |
| 3    | The automatic purge logs its errors; `purge` reads 256 entries (F3).      | yes (behaviour) | #449 |
| 4    | `retry_delay` in `persista.store.retry`, used by Redis and Postgres (F2). | no              | #450 |
| 5    | `RecordStore.read_only` and delegation; one-pass orphan check (F5, F6).   | no              | #451 |
| 6    | Refuse a `str` in `filter_by_metadata_values` (F4).                       | yes             | #452 |
| 7    | Remove `RetryPolicy.replace` (F7).                                        | yes             | #453 |

The steps are independent of each other.

## 7. Tests and gates

The conventions of `CLAUDE.md` apply. Every finding that is a bug gets a regression test that fails
on `main`.

- **`FileStore`**: each refused name (`a.b`, `tar.gz`, `lock`, `pkl`, `tmp`); two stores with codecs
  whose names end alike (`gz`, `targz`) on one directory list, count and clear their own files only.
- **Retry pause**: unit tests of `retry_delay` (bounds, first attempt); a patched unit test that
  `RedisStore._update` sleeps once per conflict, and the integration test against a real server in
  `test_redis_concurrency.py` that concurrent `merge` keeps every field.
- **Cache**: with `auto_purge` and an entry that cannot be decoded, the triggering `set` and `aset`
  return, log one warning and store the value; `purge` still raises. Purge tests with more than 256
  entries go to `tests/integration/`.
- **Records**: a `str` and `bytes` of values raise; `read_only` of both kinds of stores;
  `set_batches` on a closed and a read-only store, and with duplicate ids in one and two batches,
  passes unchanged; the orphan check consumes a generator once.
- **Documentation**: an integration test already runs the doctests of the guides; the import claim is
  covered by `tests/integration/test_lazy_imports.py`.
- **Coverage**: 100 % of the added and changed lines, without `# pragma: no cover`.
- **Benchmark gate** (`tests/benchmarks/`): the sync paths of the stores are not slower than on
  `main`.

## 8. Decisions for the maintainer

**D1. Refuse dots in `FileStore` codec names?** _Recommended: yes._ One rule that cannot be wrong.
Alternative: compare the text after the first dot of a file name with the whole extension, which
keeps names such as `tar.gz` but makes a key with a dot ambiguous to read and to test. Data already
written with a dotted name is no longer listed until the files are renamed; the migration page must
say so.

**D2. Swallow the errors of the automatic purge?** _Recommended: yes, with a warning._ The caller
asked for a write, not for a purge. Alternative: keep the errors, and document that a bad entry makes
later writes raise.

**D3. Pause the Redis retries?** _Recommended: yes._ It costs a little on two writers and saves half
or more of the requests beyond that. Alternative: a server-side Lua script for `merge`, which would
move the conflict rules out of Python and duplicate `build_plan`.

**D4. Protect the default cache against `close`?** _Recommended: no, document it._ A cache that
ignores `close` is a second lifecycle rule to maintain.

**D5. Delete `reviews/persista-review.md`?** _Recommended: yes._ The history keeps it.

## 9. Considered and not proposed

- **`Record` refusing metadata keys that are not `str`.** Mixed key types raise `TypeError` in the
  analyses that sort keys, and a JSON store refuses them: the failure is already loud, and a check on
  every construction would slow down every read of a `RecordStore`.
- **Purging in the background.** With 200,000 live entries, the write that triggers an in-memory
  purge takes about 100 ms, against 2 µs for a median write **[verified]**. It is rare, documented,
  and a background thread would cost more than it saves.
- **An atomic delete-if for `purge`**, so that it cannot remove an entry replaced meanwhile. The
  result is a cache miss, and it needs a new primitive in every backend.
- **Paging the keys of `RedisStore` with `SSCAN`.** It can return a key twice, so exactly-once needs
  the set of the seen keys, which is the memory that paging should save.
- **Merging `persista.utils.canonical` and `persista.store.predicate`**, which define the same
  equality twice: one hashes, one compares, and the unit tests state that they agree.

## 10. Not covered

- New backends, such as Valkey (issue #56). It needs the sync primitives only.
- A per-key TTL, or a size limit and eviction of the live entries of a cache.
- `FileStore` does not flush to the disk (`fsync`), and a process killed during a write can leave a
  temporary file that nothing removes.
- `set_batches` does not accept an async iterable.
- The tests were run but not reviewed line by line, and downstream use of `persista` was not checked.
