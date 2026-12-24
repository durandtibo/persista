# `persista`: target state and the changes to reach it

This document describes the design that `persista` should have, then the changes to make to the
current implementation (`main`, `27799a6`) to get there. It starts from the guarantees of the user
guides (`docs/docs/uguide/`, the **Properties** tables), the `BaseStore` docstring and `CLAUDE.md`.
It replaces the previous target state, whose changes were merged (#369 to #381).

The previous round gave the library one implementation of each contract. That design is sound and
stays. What is left is a set of places where a backend or a helper still has its own rule, where a
guarantee stops earlier than it needs to, or where code exists only for the past: **one extension
point that works with every backend, one equality, one retry policy, and less code**. Breaking
changes are accepted, and the future state is more important than the past one.

Items marked **[verified]** were reproduced by throw-away probes (Python 3.14.10, SQLite 3.53.1, a
local PostgreSQL server, macOS; scripts kept outside the repository). Items marked **[reading]** come
from the code. The unit tests pass on `main` (3,820 passed, 3 skipped); the integration tests were
not run. No Redis server was used. Nothing in `src`, `tests` or `docs` was changed.

## Constraints

1. **Simple and easy to maintain.** `src` is 13,481 lines, 7,248 of them in `store`. A change that
   adds behaviour must remove code or reuse a shared piece.
2. **Breaking release.** The package is in alpha (`0.0.4a3`). No adapter, alias or deprecation
   period. The migration page lists the changes.
3. **No slower on the common paths**: `get`, `get_many`, `set_many` and an indexed `filter`
   (section 7).
4. **`CLAUDE.md` applies**: keyword-only options, guarded imports, one pull request per change.

## 1. Properties

These are the rules that the target must satisfy. Each one should hold **by construction**, in one
shared piece of code, and not by the discipline of each backend or caller. A row marked _new_ or
_stronger_ differs from the current guides.

### 1.1 The package

| Property                                              | Statement                                                                                                                                                    | Enforced by                       |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------- |
| One contract                                          | Changing the backend of a store, cache or record store does not change the calling code. Backend limits raise.                                               | `BaseStore`, contract tests       |
| Sync and async parity                                 | Every operation that touches a backend has an `a`-prefixed twin with the same arguments, results and errors.                                                 | `BaseStore`, contract tests       |
| No silent wrong result (_stronger_)                   | An input or option that cannot be honoured raises. It is never ignored, dropped or confused with another.                                                    | validation in one place           |
| Explicit lifecycle (_stronger_)                       | No constructor and no function that builds an object connects. `open`/`aopen` do. A closed object raises.                                                    | `BaseStore`                       |
| Optional libraries stay optional and lazy (_changed_) | Importing a package imports no optional library: the module that needs one imports it when it is used. A missing or broken one raises `MissingPackageError`. | coola's helpers, an import test   |
| Layered                                               | `utils` ← `store` ← `cache` ← `http`; `store` ← `record`. Nothing imports `testing`.                                                                         | `lint-imports`                    |
| Secrets stay private                                  | A password never appears in a `repr`, a log message or an error of `persista`. `to_uri` is the one exception.                                                | the stores' `repr`, tests         |
| Small extension (_stronger_)                          | A new backend implements the primitives and its URI methods. A new codec implements four members and works with **every** backend.                           | `BaseStore`, the `Codec` protocol |

### 1.2 `persista.store`

| Property                      | Statement                                                                                                                   | Enforced by                |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------------------- | -------------------------- |
| Key and value domain          | A key is a `str`, compared exactly. A value is a `dict` that the codec can encode. A backend limit raises before any write. | `BaseStore`, each backend  |
| Round trip and isolation      | `get` returns `decode(encode(value))`; mutating a passed or returned value never changes the stored one.                    | the codec, applied by base |
| Atomic conflicts (_stronger_) | `raise`, `skip` and `merge` are atomic against every writer of the database or server, including other programs.            | `_update` of each backend  |
| One conflict rule (_new_)     | Two writes of one key in one call or batch follow `on_conflict`, like two calls.                                            | one function               |
| One filter semantics          | `filter` matches top-level fields with the types of JSON, identically everywhere.                                           | one predicate in the base  |
| Bounded reads (_stronger_)    | An iteration holds at most `batch_size` values; a `filter` holds its matches and one batch.                                 | each backend               |
| Stable iteration              | A key present during a whole iteration is yielded exactly once.                                                             | `_iter_batches`            |
| Durable, owned data           | No TTL. A store only touches its own path, table or namespace.                                                              | the base, the constructors |

`FileStore` stays atomic within one instance only, and writes made without a store on SQLite or
DuckDB follow the rules of the database.

### 1.3 `persista.cache`

| Property                  | Statement                                                                                                    | Enforced by   |
| ------------------------- | ------------------------------------------------------------------------------------------------------------ | ------------- |
| Hit or miss               | A hit returns the stored value; an expired or absent key is a miss; a cached `None` is distinct from a miss. | `Cache`       |
| No false hit (_stronger_) | A function whose name does not identify its behaviour (lambda, closure) is refused without `key=`.           | `memoize`     |
| Explicit keys             | An argument that cannot be encoded raises; it is left out only when named in `ignore`.                       | `memoize`     |
| One TTL rule              | `None` (never expires), `0` (delete) or positive; negative and `NaN` raise.                                  | one function  |
| Owns its store            | `clear` clears the whole store.                                                                              | documentation |
| Reclaimable (_new_)       | Expired entries can be removed without clearing the live ones.                                               | `Cache.purge` |

### 1.4 `persista.record`

| Property                  | Statement                                                                                                          | Enforced by    |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------ | -------------- |
| Plain value               | A `Record` is an id and a read-only metadata mapping: comparable, hashable, picklable.                             | `Record`       |
| Thin layer                | `RecordStore` converts records and delegates: same names, strategies, filter semantics, errors and argument types. | one class      |
| One equality (_stronger_) | `==`, filters, ids and analyses agree on every value that they all accept.                                         | one definition |
| Honest analyses           | An approximate analysis says so.                                                                                   | review, tests  |
| No side effect            | No function modifies its input; each accepts any iterable, consumed once.                                          | tests          |

### 1.5 `persista.http`, `persista.utils` and `persista.testing`

| Property        | Statement                                                                                                        | Enforced by        |
| --------------- | ---------------------------------------------------------------------------------------------------------------- | ------------------ |
| Transparent     | A request behaves as with the wrapped client, plus retries and an optional cache.                                | the client wrapper |
| Safe retries    | Only idempotent methods are retried unless told otherwise; the delay is bounded; the same rule for every client. | one `RetryPolicy`  |
| Sound cache     | A cached response is served only for an equal request; an authenticated request is not cached.                   | the cache key      |
| Utils is a leaf | `utils` holds only helpers that the library uses, and imports no other sub-package.                              | `lint-imports`     |

### 1.6 Not guaranteed

Transactions across calls; cancellation of a call that runs in a thread; iteration order; the
options of a store in its URI; a single computation for concurrent cache misses; a size limit of a
cache; HTTP cache headers; safety of `pickle` with untrusted data.

## 2. What differs today

### 2.1 Stores

| #   | Finding                                                                                                                                                                                                                                                                                                                                     | Status                                         |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------- |
| S1  | **The `Codec` protocol is public, but 5 of the 7 backends that encode reject a new codec.** `SQLiteStore`, `DuckDBStore`, `FileStore`, `LmdbStore` and `PostgresStore` accept only the names `json` and `pickle`; only `InMemoryStore` and `RedisStore` take any codec. A compressed or msgpack codec cannot be used with a local database. | [verified], [reading] Redis                    |
| S2  | **A SQL `filter` reads every candidate into memory at once** (`fetchall`), while the other backends read batches. One match among 50,000 rows of 1 KB, on a boolean field: 59 MiB peak on SQLite, under 1 MiB in memory.                                                                                                                    | [verified]                                     |
| S3  | **PostgreSQL conflicts only hold among `PostgresStore` writers.** A plain `UPDATE` between the read and the write of a `merge` is lost. The advisory locks that give this partial guarantee are three lock statements, a threshold of 64 keys, two lock spaces and pipelines.                                                               | [verified] lost update, [reading] code         |
| S4  | **`set_batches(..., on_conflict="raise")` keeps the last of two equal keys of one batch** and raises for the same two keys in two batches. The result depends on `batch_size`. `RecordStore` has its own rule that resolves them.                                                                                                           | [verified]                                     |
| S5  | **`from_uri(read_only=True)` is ignored** by five classes: a `FileStore` built so accepts writes. `store_from_uri` returns an **open** store, unlike every constructor and `from_uri`.                                                                                                                                                      | [verified]                                     |
| S6  | **`NullStore` has no `codec`**: `Cache(NullStore())`, documented as "disable the cache", raises `TypeError` for a value that the default cache accepts (a `set`).                                                                                                                                                                           | [verified]                                     |
| S7  | **Code for the files of an earlier alpha**: `FileStore` keeps `_shadowed`, `_find_shadowed_names`, `_is_shadowed` and `_check_not_shadowed` (about 90 lines) for files named before upper-case letters were escaped.                                                                                                                        | [reading]                                      |
| S8  | **An async-only user of a server store holds two connections**: `aopen` opens the sync one, then the first call the async one. The sync PostgreSQL connection is not reopened after a network error, while the async one is.                                                                                                                | [verified] two connections, [reading] the rest |

### 2.2 Cache

| #   | Finding                                                                                                                                                                 | Status     |
| --- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------- |
| C1  | **Closures and lambdas share results**: `make(1)()` and `make(2)()` both return `1`; two memoized lambdas return the result of the first. This is documented, not safe. | [verified] |
| C2  | An object with an `async def __call__` is wrapped as a sync function, and the coroutine is cached: `TypeError: cannot pickle 'coroutine' object`.                       | [verified] |
| C3  | Expired entries that are never read stay until `clear`, which also removes the live ones.                                                                               | [reading]  |

### 2.3 HTTP

| #   | Finding                                                                                                                                                                                                                                                                                   | Status    |
| --- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------- |
| H1  | **Two retry implementations.** `http.requests` subclasses `urllib3.Retry` and overrides `increment`, `get_retry_after`, `sleep_for_retry` and `get_backoff_time` to approximate `RetryPolicy`; it still differs (no delay before the first retry, `backoff_factor`, other error classes). | [reading] |

### 2.4 Records and utils

| #   | Finding                                                                                                                                                                                                                                                                   | Status     |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------- |
| R1  | `RecordStore.get_many(generator)` raises `ValueError: zip() argument 2 is longer than argument 1`; `BaseStore.get_many` accepts the same generator.                                                                                                                       | [verified] |
| R2  | **Three equalities.** `Record("a", {"x": 1}) == Record("a", {"x": True})`; filters treat a list and a tuple as equal; ids and analyses do not. A JSON store reads a tuple back as a list, so `diff_records` reports a change for a record that was only written and read. | [verified] |
| U1  | `utils.path.prepare_store_path` and `store.validation.check_is_closed` are used by no library code.                                                                                                                                                                       | [verified] |

### 2.5 Optional dependencies

coola 2.0.0 handles them in four parts: (a) `is_<name>_available` uses `module_available`, which
imports the library, behind `availability_cache`; (b) `check_<name>` raises `MissingPackageError`;
(c) a module imports its library at module level, or else a stand-in of `coola.utils.fallback`
that raises when used; (d) a package imports the names of such modules on first use, with
`lazy_exports`. `persista` only shares (b).

| #   | Finding                                                                                                                                                                                                                                                                                                        | Status                                             |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| O1  | **A broken installation is reported as available.** `is_<name>_available` uses `package_available`, which only finds the module. With a `duckdb` that fails to import, `is_duckdb_available()` is `True`, the test marks do not skip, and `DuckDBStore().open()` raises the bare `ImportError` of the library. | [verified]                                         |
| O2  | **Two ways to import a library.** Most modules use `persista.utils.lazy`, a module proxy of its own; `http.requests` and `record.fake` import at module level with no stand-in.                                                                                                                                | [verified] for the two modules, [reading] the rest |

### 2.6 Reuse of coola

`persista` depends on `coola>=2.0,<3.0` and uses its display mixins, `batchify`, `BloomFilter`,
`sanitize_path` and two import helpers. coola `main` (`b7e0247`) only adds a JSONL loader and saver
to 2.0.0, so everything below is in the required version.

| #   | Finding                                                                                                                                                                                                                                                                               | Status                                     |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------ |
| K1  | **No use of `coola.validation`**, which `CLAUDE.md` asks for. The checks are written by hand and uneven: `validate_batch_size` accepts `True`, `2.5` and `NaN` and fails on `"3"` with the message of `<`; `Cache(default_ttl=True)` is accepted; the retry settings reject a `bool`. | [verified] stores and TTL, [reading] retry |
| K2  | The default cache is a dict and a lock, where `CLAUDE.md` asks for `coola.utils.singleton.LazySingleton`, which also replaces its lock in a forked process.                                                                                                                           | [reading]                                  |
| K3  | `testing.fixtures` writes 18 `skipif` marks that `coola.testing.marks.requires` builds, and `utils.imports` wraps `rich`, which coola already checks.                                                                                                                                 | [reading]                                  |

### 2.7 What is right and must not regress

The `BaseStore` template (validation, codec, conflict plan, async twins); one class for sync and
async; constructors that do not connect; the strict `JsonCodec`; one filter predicate with a
push-down that can only narrow; keyset iteration; atomic file writes; `WATCH` conflicts in Redis;
one client per event loop; the canonical encoding and its use in cache keys; the HTTP cache key
built from the real request; the import layering; the test suite.

## 3. Target design

The architecture does not change:

```text
persista.http      HttpClient / AsyncHttpClient --------- optional ----.
persista.record    Record, RecordStore, filters, analysis             v
                          |                                     persista.cache   Cache
                          v                                           |
persista.store     BaseStore: validate -> encode -> primitive -> decode
                          |        \__ conflicts, filter predicate, async twins
                          v
                   InMemory  File  SQLite  DuckDB  LMDB  Redis  PostgreSQL  Null
persista.utils     imports, canonical encoding, hashing
```

### 3.1 A codec that works everywhere (S1, S6)

```python
class Codec(Protocol):
    name: str  # "json", "pickle", "json+gzip": URI scheme and file extension
    binary: bool  # whether encode returns bytes (else str)

    def encode(self, value: dict[str, Any]) -> str | bytes: ...
    def decode(self, payload: str | bytes) -> dict[str, Any]: ...
```

No backend keeps a table of codec names:

| Backend     | Derived from the codec                                                                |
| ----------- | ------------------------------------------------------------------------------------- |
| SQL stores  | value column: the JSON type if `name == "json"`, else `BLOB`/`BYTEA` or `TEXT`        |
| `FileStore` | extension `.<name>`, except `.pkl` for `pickle`, so that existing files are read      |
| URIs        | `sqlite` for `json`, else `sqlite+<name>`; a name that is not built in needs `codec=` |
| `NullStore` | `NullStore(*, codec=None)`                                                            |

`name` is validated once, in `BaseStore` (lower-case letters, digits, `+`, `-`, `.`). The
push-down stays limited to `type(codec) is JsonCodec`. Existing tables and files keep their layout.

### 3.2 One primitive for `filter` (S2)

`_filter_candidates`, `_afilter_candidates` and the two `_select_candidates` pairs become one
primitive that receives the matching function of the base, so a backend cannot change the semantics:

```python
def _filter(
    self,
    fields: Mapping[str, Any],
    select: Callable[[Mapping[str, Payload]], dict[str, dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """Return ``select(batch)`` for batches that hold every match."""
```

- The default calls `select` on the batches of `_iter_batches`, with the lock taken per batch, as
  today.
- The SQL stores run **one** query and read it with `fetchmany` (a server-side cursor in
  PostgreSQL), under one lock.
- The default async twin runs `_filter` in one thread call; Redis and PostgreSQL override it.

Do **not** turn the SQL filter into keyset batches. With an expression index and half of 100,000
rows matching, SQLite sorts the matches again for every batch: 1,978 ms instead of 30 ms
**[verified]**.

### 3.3 PostgreSQL conflicts without advisory locks (S3)

`_update` becomes a `REPEATABLE READ` transaction that is run again when the server reports a
conflict. The plan is already documented as pure and callable again (Redis does that):

```python
while True:
    try:
        with connection.transaction():  # REPEATABLE READ
            existing = read(keys)
            items = plan(existing)
            update(items of existing keys)  # UPDATE
            insert(items of other keys)  # plain INSERT, no ON CONFLICT
        return
    except (SerializationFailure, DeadlockDetected, UniqueViolation):
        pause_with_jitter()
```

Overwrite, delete and `clear` become single statements (keys sorted, run again on a deadlock).
This removes `_LOCKS`, the lock spaces, `_lock_statement`, `_lock_params`, `_locked_transaction`,
its async twin and the pipelines.

A prototype on a local server **[verified]**:

| Case                                                      | Result                                  |
| --------------------------------------------------------- | --------------------------------------- |
| another program inserts or updates between read and write | the plan runs again; its change is kept |
| another program deletes between read and write            | the plan runs again on the absent key   |
| two concurrent `raise` of one new key, 100 trials         | one winner in every trial               |
| 8 writers, 50 `merge` each, on one key                    | 400 of 400 fields, 830 retries, 0.22 s  |
| 8 writers, 1,600 `merge` of distinct keys                 | no retry                                |

The cost is contention on a hot key: the same 400 merges take 0.13 s with today's locks, which wait
instead of retrying. The `UPDATE`/`INSERT` split is required: with an upsert, a concurrent delete
is not detected. `SERIALIZABLE` is not needed, and it retried 739 times on distinct keys.

The sync connection is replaced when it is found closed, as the async one is (S8).

### 3.4 One conflict rule and honest options (S4, S5)

- `persista.store.plan` gets `collect_items(pairs, on_conflict)`, which resolves the pairs that
  share a key. `set_batches` and `RecordStore.set_many` both use it, and `RecordStore._to_items`
  goes away.
- `from_uri(uri, **kwargs)` passes `kwargs` to the constructor. There is no `read_only` parameter in
  the base: a store without the option raises `TypeError`.
- `store_from_uri(uri, **kwargs)` returns a store that is **not open**:
  `with store_from_uri(uri) as store:` keeps working.

### 3.5 Deletions (S7, U1)

The shadowing code of `FileStore`, `utils/path.py`, `check_is_closed`, and the tests of the three.

### 3.6 Cache (C1-C3)

- `memoize` raises `TypeError` at decoration, without `key=`, for a lambda or a function that
  captures variables of an enclosing scope (`co_freevars`, ignoring `__class__`, which `super()`
  adds). Module functions, methods and local functions without captured variables are unchanged.
- A function is async if it, or its `__call__`, is a coroutine function. A generator function is
  refused at decoration.
- `Cache.purge() -> int` (and `apurge`) deletes the expired entries, reading the store with
  `iter_batches`. It is about 20 lines and needs no new primitive. It has the race of `get`, already
  documented: an entry rewritten between the read and the deletion is removed.

### 3.7 Records (R1, R2)

- `RecordStore.get_many` and `aget_many` make a list of the ids first.
- There is one equality, that of `values_equal`: `encode_value` encodes a tuple as a list and a
  frozenset as a set, and `Record.__eq__` compares the metadata with `values_equal` (with an
  identity shortcut, so that a record with a `NaN` equals itself). The cache keys keep the types
  apart: they use `encode_canonical` without `numbers_by_value`. The differences left are the
  values that `values_equal` compares and the encoding refuses (`datetime`, subclasses, `NaN`).

### 3.8 HTTP (H1)

`fetch_response` becomes a loop over `RetryPolicy`, like `HttpClient._send` (decision D1).

### 3.9 Optional dependencies, as in coola (O1, O2)

```python
# persista/utils/imports.py
@availability_cache
def is_redis_available() -> bool:
    return module_available("redis")


# persista/store/redis.py
if TYPE_CHECKING or is_redis_available():
    import redis
else:
    from persista.utils.fallback.redis import redis


# persista/store/__init__.py, with the same imports under TYPE_CHECKING for the type checkers
__getattr__, __dir__ = lazy_exports(__name__, {"RedisStore": "persista.store.redis"}, globals())
```

- `persista.utils.fallback` gets one stand-in per library, built with
  `coola.utils.fallback.factory`, with the attributes that `persista` reads.
- The constructors and functions keep their `check_<name>()` call.
- `lazy_exports` serves the four optional stores in `persista.store`, the two clients in
  `persista.http.httpx` and `print_metadata_stats_report` in `persista.record.analysis`. The URI
  registry names the built-in classes and imports one when its scheme is used.
- `persista.utils.lazy` (`LazyModule`, `lazy_import`) is deleted.
- `is_<name>_available` now imports the library, so importing `persista.testing.fixtures` imports
  every installed one.
- The rule of `CLAUDE.md` ("do not import them at module level") is rewritten in the same change.

This is a consistency gain, not a size gain: the stand-ins are more code than the proxy.

### 3.10 What to take from coola (K1-K3)

| `persista` code                                                                                    | coola replacement                                                              | Where   |
| -------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ | ------- |
| integer, range and membership checks of `store.validation`, `cache.ttl`, `http.retry` and `record` | `validate_int`, `validate_number`, `validate_gt`, `validate_ge`, `validate_in` | step 12 |
| `_state` and `_lock` of `cache.interface`                                                          | `LazySingleton` (`get`, `set`)                                                 | step 12 |
| the marks of `testing.fixtures`                                                                    | `requires(is_<name>_available(), "<name>")`                                    | step 12 |
| `is_rich_available`, `check_rich`                                                                  | those of `coola.utils.imports`, re-exported                                    | step 10 |
| the lambda test of 3.6                                                                             | `coola.utils.introspection.is_lambda_function`                                 | step 7  |
| `utils/lazy.py` and the availability checks                                                        | 3.9                                                                            | step 10 |

`validate_batch_size` goes away as a function of one check: its callers call `validate_int` and
`validate_gt`. Checks of a type go through `validate_number` before a comparison, so that a `bool`
is refused everywhere. The exception types stay `TypeError` and `ValueError`; the messages change.
The names exported by `testing.fixtures` and `utils.imports` stay.

The `rich` stand-in of coola cannot be used as it is: it lacks `Console`, `Group`, `Table`, `Text`
and `rich.markup.escape`, which `metadata_print` reads.

Looked at, and **not** to be reused:

| coola                                                                | Why not                                                                                                                                                                                         |
| -------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `coola.hashing` (`hash_object`, stable registry), `coola.identifier` | No equality of numbers by value (`1` and `1.0` differ), which 3.7 needs; 2.5 to 3 times slower (1,000 items: 3.1 ms against 1.0 ms) **[verified]**; every cache key and record id would change. |
| `coola.io` savers                                                    | They save an object and have no public helper to write the bytes of a codec atomically.                                                                                                         |
| `coola.registry.Registry` for the URI schemes                        | A dict of five lines does the work.                                                                                                                                                             |
| `coola.formatting.secret.mask_secret`                                | It masks a secret, it does not find the one in a URL.                                                                                                                                           |
| `coola.equality`                                                     | Its equality is stricter than the one of the filters (3.7).                                                                                                                                     |
| `coola.utils.stats`, `coola.reducer`                                 | No analysis of `persista` computes a quantile.                                                                                                                                                  |

A `numbers_by_value` option of `coola.hashing` would be a change to coola, and is not proposed here.

## 4. Public API after the change

Only the changes; every other name stays.

| Change                                                                | Breaking                                 |
| --------------------------------------------------------------------- | ---------------------------------------- |
| `Codec.binary` is required                                            | custom codecs                            |
| `_filter_candidates` replaced by `_filter`                            | custom stores that override it           |
| `from_uri` has no `read_only` parameter of its own                    | callers that pass it to the other stores |
| `store_from_uri` returns a closed store                               | callers that do not use `with` or `open` |
| `set_batches` applies `on_conflict` inside a batch                    | duplicate keys now raise, skip or merge  |
| `NullStore(codec=...)`, `Cache.purge`, `Cache.apurge`                 | no                                       |
| `memoize` refuses lambdas and closures without `key=`                 | yes                                      |
| `persista.utils.lazy` removed; availability checks import the library | yes                                      |
| the validators refuse `bool` and non-integers; their messages change  | yes                                      |
| `==` of records, ids of metadata with a tuple                         | yes                                      |
| `create_session`, `backoff_factor`, `urllib3` extra removed (D1)      | yes                                      |

Stored data stays readable. The ids of `Record.from_metadata` change for metadata that contains a
tuple or a frozenset, and the files that the alpha versions before #374 wrote for keys with
upper-case letters are no longer detected.

## 5. Expected effect on the size

| Part                  | Expected change  | Why                                                    |
| --------------------- | ---------------- | ------------------------------------------------------ |
| `store/postgres.py`   | about -200 lines | no advisory locks                                      |
| `store` filtering     | about -80 lines  | one `_filter` primitive                                |
| `store/file.py`       | about -90 lines  | no shadowing                                           |
| `http/requests.py`    | about -150 lines | one retry implementation (D1)                          |
| `utils`               | about -60 lines  | unused helpers                                         |
| optional dependencies | about +100 lines | stand-ins, minus `utils/lazy.py`                       |
| `cache`, `record`     | about +50 lines  | `purge`, the closure check, shared conflict resolution |

Estimates from the code to delete; the gate is the behaviour, not the size.

## 6. Changes to reach the target state

One branch and one pull request per row (`CLAUDE.md`), each with its tests, docstrings, user guide
and migration entry. Each row leaves `main` releasable. Fixes and deletions come first.

| Step | Change                                                                                                      | Findings   | Breaking |
| ---- | ----------------------------------------------------------------------------------------------------------- | ---------- | -------- |
| 1    | **Small fixes**: `RecordStore.get_many` with any iterable; async callables; `NullStore(codec=...)`.         | R1, C2, S6 | no       |
| 2    | **Delete** the shadowing code, `utils/path.py` and `check_is_closed`.                                       | S7, U1     | files    |
| 3    | **Honest options**: `collect_items`, `from_uri(**kwargs)`, closed store from `store_from_uri`.              | S4, S5     | yes      |
| 4    | **One `_filter` primitive**; benchmarks first.                                                              | S2         | custom   |
| 5    | **PostgreSQL** conflicts by retry, and reconnection; real-server concurrency tests first.                   | S3, S8     | no       |
| 6    | **Codec** protocol with `binary`; every backend and URI derives from it; contract tests with a third codec. | S1         | yes      |
| 7    | **Cache**: refuse lambdas and closures, `purge`.                                                            | C1, C3     | yes      |
| 8    | **Records**: one equality.                                                                                  | R2         | yes      |
| 9    | **HTTP**: `fetch_response` on `RetryPolicy`.                                                                | H1         | yes      |
| 10   | **Optional dependencies** as in coola: availability checks, stand-ins, `lazy_exports`, `CLAUDE.md`.         | O1, O2     | yes      |
| 11   | **Guides**: the Properties tables of section 1, the limits that are gone, the migration page.               | all        | no       |
| 12   | **Reuse coola**: `coola.validation`, `LazySingleton`, the test marks. Independent: can go first.            | K1-K3      | yes      |

## 7. Tests and gates

The conventions of `CLAUDE.md` apply. Each finding gets a regression test that fails on `main`.

- **Contract tests** (`tests/integration/store/`): a third codec (compressed JSON) on every backend
  and through every URI; duplicate keys within and across batches for each strategy; a `filter`
  that matches nothing, one and all rows; `from_uri` with an unsupported option.
- **PostgreSQL** (real server, no patching): each row of the table of section 3.3, with a plain
  `psycopg` connection as the other program; a deadlock between overwrite and delete.
- **Cache**: lambda, closure, method with `super()`, local function, async callable, generator;
  `purge` with live, expired and no entries.
- **Records**: tuple round trip through a JSON store followed by `diff_records`; ids as literals.
- **Optional dependencies**: a fresh interpreter imports every package and no optional library is
  in `sys.modules`; a library that fails to import counts as missing; the unit tests pass without
  the optional libraries installed.
- **coola**: `bool`, `float`, `NaN` and `str` against every integer setting; `set_cache` and
  `get_cache` from several threads.
- **Benchmarks** (`tests/benchmarks/`): add an indexed and an unindexed SQL `filter` on 100,000
  rows, and contended and uncontended PostgreSQL `merge`, before steps 4 and 5. A step that slows
  `get`, `get_many`, `set_many` or an indexed `filter` by more than 10 % on the median is not
  merged.
- Coverage of 100 % of the changed code; `ruff`, `ty`, `pyright` and `lint-imports` clean.

## 8. Decisions for the maintainer

The decisions of the previous round stand and are not reopened: no typed stores, no native async
SQLite, store URIs kept, the strict `JsonCodec`, escaped upper-case file names, no key limit shared
by all backends, `record.analysis` kept, no retry of `POST`. One part of "keep `requests` support"
is reopened (D1).

| #   | Question                                          | Recommendation                                                                                                                                                           |
| --- | ------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| D1  | Keep `create_session`?                            | **No.** Keep `fetch_response`, on `RetryPolicy`. A retrying `Session` needs the `urllib3` subclass; users who want one can mount their own adapter. Keeping it keeps H1. |
| D2  | PostgreSQL: retry or advisory locks?              | **Retry** (3.3): less code and a stronger guarantee. Keep the locks if many writers on the same keys are a main use.                                                     |
| D3  | Refuse closures and lambdas?                      | **Yes.** A wrong result is worse than an error that says to pass `key=`. It also refuses safe closures, such as a local recursive function.                              |
| D4  | One equality: is a tuple equal to a list?         | **Yes**, as in the filters and in the JSON stores. The alternative, strict filters, cannot work with a codec that reads tuples back as lists.                            |
| D5  | Connect the sync client of a server store lazily? | **No.** Two connections cost less than a second lifecycle in the base (S8). Document it.                                                                                 |
| D6  | Keep `record.fake` (and the `faker` extra)?       | **Open.** It is test data in a storage library (72 lines). Removing it drops an extra; recommended if no dependent uses it.                                              |

## 9. Not covered

- A query language (ranges, `OR`, nested fields), pagination or counting of filter results.
- TTL in the stores, a size limit or eviction in the cache, single computation of concurrent misses.
- A `table` option for SQLite and DuckDB, as PostgreSQL has.
- Jitter in the HTTP backoff, a deadline for a whole call, HTTP cache headers.
- A public contract test suite in `persista.testing` for third-party stores and codecs.
- The CI workflows and the release process, which this review did not examine.
