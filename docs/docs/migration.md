# Migration Guide

:book: This page lists the breaking changes of the redesign of `persista`, for code written for
`persista` 0.0.4a3, and their effect on the data that this version stored. There is no alias, no
deprecation period and no migration code. If you upgrade from an older release, other changes can
apply.

## Stored Data

**Read this section before you upgrade a program that keeps data.** To keep data that the new
version cannot read, read it with the old version and write it with the new one, into a new
location. The two versions cannot be imported in one process, so export the data to a file in
between, or use two environments. Make a copy of your data first.

| Data written by the old version                       | With the new version                                                                       |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| `SQLiteStore`, `DuckDBStore`, `LmdbStore` (JSON)      | read as it is                                                                              |
| `PostgresStore` (JSON)                                | read after you change the type of the column (see below)                                   |
| `PickleSQLiteStore`, `PickleLmdbStore`                | read with `SQLiteStore(path, codec=PickleCodec())` or `LmdbStore(path, codec=...)`         |
| `JsonFileStore`, `PickleFileStore`                    | read with `FileStore` if the key has no upper-case ASCII letter; other files are not found |
| `RedisStore`, `PickleRedisStore`                      | **not found**: the layout of the Redis keys changed                                        |
| typed tables (`TypedSQLiteStore`, `TypedDuckDBStore`, | **not readable**: opening the table raises `ValueError`                                    |
| `TypedPostgresStore`)                                 |                                                                                            |
| `SQLiteRecordStore`, `DuckDBRecordStore`              | **not readable**: they used typed tables                                                   |
| `RecordStore` over a JSON store                       | read as it is, with the same ids                                                           |
| entries of a `Cache` written with explicit keys       | read if the backing store is read (see the rows above)                                     |
| entries of memoized functions and of the HTTP cache   | **never hit again** (new keys); they stay in the store until it is cleared                 |
| ids made by `Record.from_metadata`                    | stored records keep their ids, but **the same metadata gets a new id**                     |

- **PostgreSQL.** An existing table must have exactly the columns `key TEXT PRIMARY KEY` and
  `value` (`JSON`, or `BYTEA` with a `PickleCodec`): a table with other columns, which was accepted
  before, is rejected. A JSON table of the old version has a `JSONB` column. Change it once, with the
  name of your table:
  `ALTER TABLE store ALTER COLUMN value TYPE json USING value::text::json`. An integer filter now
  uses a B-tree index on `((value->>'<field>'))`, as a string filter does: drop a GIN index on
  `value` before the `ALTER TABLE`, which fails with it. A key of more than 2692 UTF-8 bytes is
  listed by `keys` and by the iterations and removed by `clear`, but the methods that take a key
  reject it.
- **NaN and infinity.** A JSON value that the old version stored with `NaN` or an infinity is
  read, but writing it back, also through `on_conflict="merge"`, raises `ValueError`.
- **File stores on a case-insensitive file system** (the default of macOS). An old file
  such as `User.json` is not listed, but the file system gives it to the key `user`, which reads it
  and overwrites it. Rename or remove these files before you use the directory.
- **Mixed versions.** Do not let the two versions write the same data at the same time. In
  PostgreSQL, the old version takes advisory locks that the new one ignores.

## Packaging and Utilities

| Removed                                                    | Replacement                                                  |
| ---------------------------------------------------------- | ------------------------------------------------------------ |
| the `aiosqlite` extra and its helpers and `pytest` marks   | nothing to install: `SQLiteStore` runs its calls in a thread |
| `persista.utils.imports.<name>_available` (the decorators) | `if is_<name>_available():`                                  |
| `persista.utils.imports.raise_<name>_missing_error`        | `check_<name>()`                                             |
| the modules `persista.utils.imports.<name>`                | `persista.utils.imports`                                     |
| `persista.utils.asyncio` (`EmptyAsyncIterator`)            | an async generator of your own                               |
| `persista.utils.path.prepare_store_path`                   | `coola.utils.path.sanitize_path`, then `Path.mkdir`          |

`rich` got the functions `is_rich_available` and `check_rich`, and `persista.testing.fixtures` the
marks `rich_available` and `rich_not_available`. The markers of the other libraries did not change:
`persista.testing.fixtures.lmdb_available` is still a `pytest` mark. Only the decorators of the same
name in `persista.utils.imports` are gone. The marks `requests_available` and
`requests_not_available` are removed with the HTTP client that used `requests`.

```pycon
>>> from persista.utils.imports import check_duckdb, is_duckdb_available
>>> if is_duckdb_available():  # replaces the @duckdb_available decorator
...     pass
>>> check_duckdb()  # raises RuntimeError if duckdb is missing

```

Importing a subpackage of `persista` (except `persista.testing`) imports no optional library. The
[properties of the package](uguide/package.md#properties) say when a driver is imported.

## Optional Libraries

- A store, an HTTP client or `print_metadata_stats_report` now imports its library when it is
  imported from its package, not when it is first used.
- `is_<name>_available` imports the library, so a broken installation counts as missing, and
  importing `persista.testing.fixtures` imports every installed one.
- `persista.utils.lazy` (`LazyModule`, `lazy_import`) is removed.

## Argument Checks

- The checks of integers, ranges and `on_conflict` use `coola.validation`: the exception types are
  the same (`TypeError`, `ValueError`), but the messages changed.
- A `bool`, a float or another type is refused for every integer setting (`batch_size`,
  `max_retries`, `top_k`, `num_hashes`, ...), and a `bool` for `ttl`.
- `persista.store.validation.validate_batch_size` is removed.
- `on_conflict` is exactly `"raise"`, `"skip"`, `"overwrite"` or `"merge"`: the case and the
  surrounding spaces are no longer ignored, and `persista.store.validation.normalize_on_conflict` is
  removed.
- A `Record` whose `id` is not a `str` raises `TypeError` when it is built.
- A closed store, cache or record store raises `RuntimeError` before its arguments are checked.
- The functions that validate an argument or a state are named `validate_*`, not `check_*`:

| Old                                            | New                                               |
| ---------------------------------------------- | ------------------------------------------------- |
| `persista.store.validation.check_is_open`      | `persista.store.validation.validate_is_open`      |
| `persista.cache.memoize.check_memoize_options` | `persista.cache.memoize.validate_memoize_options` |
| `persista.store.codec.check_is_dict`           | `persista.store.codec.validate_is_dict`           |
| `persista.store.codec.check_json_content`      | `persista.store.codec.validate_json_content`      |
| `persista.store.sql.check_table_layout`        | `persista.store.sql.validate_table_layout`        |

The `check_<library>` functions of `persista.utils.imports` keep their names.

## Stores

### Removed Classes, Functions and Modules

| Removed                                                               | Replacement                                                  |
| --------------------------------------------------------------------- | ------------------------------------------------------------ |
| `JsonFileStore(path)`                                                 | `FileStore(path)`                                            |
| `PickleFileStore(path)`                                               | `FileStore(path, codec=PickleCodec())`                       |
| `PickleSQLiteStore(database)`                                         | `SQLiteStore(database, codec=PickleCodec())`                 |
| `PickleLmdbStore(path)`                                               | `LmdbStore(path, codec=PickleCodec())`                       |
| `PickleRedisStore(url)`                                               | `RedisStore(url, codec=PickleCodec())`                       |
| `TypedSQLiteStore`, `TypedDuckDBStore`, `TypedPostgresStore`          | the JSON stores, with an [expression index][index] if needed |
| `BaseFileStore`, `BaseSQLiteStore`, `BaseDuckDBStore`,                | `BaseStore`                                                  |
| `BaseLmdbStore`, `BaseRedisStore`, `BasePostgresStore`                | `BaseStore`                                                  |
| `SQLiteStore.from_path(path, read_only=True)`                         | `SQLiteStore(path, read_only=True)`                          |
| `filter_items`, `afilter_items`, `SQLFilterStore`                     | `filter`, `afilter`                                          |
| `get_columns_info`, `show_columns_info`                               | the native `connection`                                      |
| `InMemoryStore.data`                                                  | `get`, `keys`, `iter_batches`                                |
| `split_present_missing` (`persista.store.keys`)                       | two comprehensions over `contains_many`                      |
| `resolve_conflicts`, `aresolve_conflicts`                             | the base class resolves the conflicts                        |
| `validate_value_schema`, `validate_column_type`                       | nothing: there is no value schema                            |
| `ThreadedAsyncStoreMixin`, `athread_iter` (`persista.store.threaded`) | `BaseStore`, which derives the async methods                 |
| `persista.store.async_close`                                          | `await store.aclose()`                                       |
| `persista.store.factory`, `resolve_store`                             | [`coola.factory.resolve_object`](#factories)                 |
| the validation functions imported from `persista.store`               | import them from `persista.store.validation`                 |

[index]: uguide/store.md#indexing-a-filtered-field

```pycon
>>> from persista.store import InMemoryStore, PickleCodec, SQLiteStore
>>> from persista.store.validation import validate_key  # not from persista.store
>>> with SQLiteStore(":memory:", codec=PickleCodec()) as store:  # PickleSQLiteStore
...     store.set("1", {"tags": {"python"}})
...     store.get("1")
{'tags': {'python'}}
>>> with InMemoryStore() as store:  # split_present_missing
...     store.set("1", {})
...     keys = ["1", "2"]
...     flags = store.contains_many(keys)
...     present = [key for key, flag in zip(keys, flags) if flag]
...     missing = [key for key, flag in zip(keys, flags) if not flag]
...     print(present, missing)
['1'] ['2']

```

### Calls That Changed

- `on_conflict` is keyword-only in `set`, `set_many`, `set_batches` and their async twins.
- `batch_size` is keyword-only in `values`, `iter_batches`, `set_batches` and their async twins.
- `filter` and `afilter` return a `dict` that maps each key to its value, not a list of values. Use
  `list(store.filter(...).values())` for the old result.
- The options added to the constructors (`codec`, `read_only`, `namespace`) are keyword-only, as are
  `codec` and `table` of `PostgresStore` and `map_size` of `LmdbStore`. `url` is the only positional
  argument of `RedisStore`.

```pycon
>>> from persista.store import InMemoryStore
>>> with InMemoryStore() as store:
...     store.set("1", {"author": "Alice"})
...     store.set("1", {"author": "Bob"}, on_conflict="skip")
...     print(store.filter(author="Alice"))
...     print(list(store.filter(author="Alice").values()))
{'1': {'author': 'Alice'}}
[{'author': 'Alice'}]

```

### Values

- Every store, **including `InMemoryStore` and `NullStore`**, passes the values through a codec,
  `JsonCodec` by default. `InMemoryStore` kept any object before: it now rejects what JSON cannot
  represent. Use `InMemoryStore(codec=PickleCodec())` to keep Python types, also for the store that
  you give to a `Cache` or a `RecordStore`.
- A tuple is read back as a list, and a subclass of a built-in type as that type. A `dict` key that
  is not a `str` (which was converted to a string by some stores), a set, `bytes` or a value that is
  not a `dict` raises `TypeError`. `NaN`, infinity, a lone surrogate and a value that contains
  itself raise `ValueError`. A write checks every value before it writes anything.
- A store never returns or keeps your object: mutating it does not change the stored value.
- A read, an iteration or a `merge` of a payload that cannot be turned into a value raises
  `DecodeError`, a `ValueError` with the unreadable `keys`, instead of the error of the codec, which
  is its `__cause__`. Catch `DecodeError` where you caught the error of `pickle` or `json`.
- `JsonCodec.decode` and `PickleCodec.decode` refuse a payload that is not a `dict`, such as `[1]`
  written by another program, which was returned as a value before. A custom codec must do the same.

- A codec needs a `binary` attribute (`True` if `encode` returns `bytes`) in addition to `name`,
  `encode` and `decode`, and a `name` of lower-case letters, digits, `+`, `-` and `.`. A store
  raises `TypeError` or `ValueError` otherwise. Any such codec now works with every store: see
  [values and codecs](uguide/store.md#values-and-codecs). Tables and files of the built-in codecs
  keep their layout.
- `persista.store.sql.check_sql_codec` is removed, and `validate_table_layout` takes `value_type`
  instead of `column_types`.

### Errors and Lifecycle

- A key that is not a `str`, or a single `str` where a list of keys is expected, raises `TypeError`.
- Every operation on a closed store raises `RuntimeError`, also with an empty input. So does an
  iteration whose store is closed while it runs.
- A key that a backend cannot keep raises `ValueError` on every operation, reads and deletes
  included (see [key limits](uguide/store.md#key-limits)).
- The async methods of `InMemoryStore`, `FileStore`, `SQLiteStore`, `DuckDBStore` and `LmdbStore`
  run one at a time, in a worker thread of the store.
- `repr` and `str` show no number of values, run no query, hide the credentials and leave out the
  arguments of the drivers.
- Closing `avalues` of a store, or `akeys`, `aiter_batches` or `avalues` of a `RecordStore`, with
  `aclose` now closes the iterator of the backend at once, and these methods are annotated as
  `AsyncGenerator`.
- `set_batches` applies `on_conflict` to two pairs with the same key in one batch, where the last one
  won before: they merge, the first one is kept (`skip`) or `KeyError` is raised (`raise`).

- The representations of the stores are built in one place: `InMemoryStore` and `NullStore` now
  show a `codec` that is not the JSON codec, as the other stores did.

- `LmdbStore` reads one page of keys at a time instead of all the keys. As with the SQL stores, a key
  written during an iteration after its position is now yielded, so a loop that writes new, greater
  keys into the store that it iterates may not end.

### Filtering

`filter` now gives the same result on every backend, with the types of JSON: `True` no longer
matches `1`, and `"1"` no longer matches `1`. `None` matches a null or absent field. Lists, tuples
and dicts are compared item by item, `NaN` matches nothing, and any name can be a field name. The
SQL stores only apply the conditions on a string or an integer in the database: used alone, the
other conditions read the whole table. In PostgreSQL, an integer filter and a string filter use the
same [B-tree index](uguide/store.md#indexing-a-filtered-field) on `((value->>'field'))`; a GIN index
on `value` is not used.

### Backends

- **SQLite.** One connection serves the sync and the async methods. `":memory:"` is a private
  database, also through its URI. `isolation_level` and `autocommit` are rejected. A writer waits
  for the others up to `timeout` (5 seconds by default), then raises `sqlite3.OperationalError`.
- **SQL stores.** `SQLiteStore` and `DuckDBStore` take a keyword-only `table` option, as
  `PostgresStore` does. `PostgresStore` is a subclass of `SQLStore`.
- **SQLite and DuckDB.** `read_only=True` never creates a file or a directory, raises if there is no
  table, and is rejected for an in-memory database. The parent directories are created by
  `open`, not by the constructor. An existing table with another layout raises `ValueError`. DuckDB
  raises `ValueError` for a key with a lone surrogate.
- **File.** Upper-case ASCII letters are escaped in the file names. A file name has at most 255
  characters. The extra keyword arguments, `extension` and `scheme` are gone. A codec name with a
  dot, such as `tar.gz`, raises `ValueError`, because a store of a codec named `gz` listed and
  deleted its files. Rename the codec, then rename its files (`k.tar.gz` to `k.targz`): the old
  files are not listed.
- **LMDB.** `readonly` and `create` are rejected (use `read_only`), the path is made absolute, and
  opening a read-only store raises `FileNotFoundError` if a file of the environment is missing.
- **Redis.** A store owns a `namespace` (`"persista"` by default), and the key `__keys__` is no
  longer reserved. `decode_responses` is rejected, and the native `client` returns `bytes`. `open`
  connects (`PING`).
  `clear` removes the keys that exist when it starts.
- **PostgreSQL.** A table name has at most 63 characters. A malformed connection string raises
  `ValueError`. `raise`, `skip` and `merge` are atomic against
  every writer of the table, and run again when another transaction changes one of their keys.

### Async Methods

- Every async method runs the sync method in a thread. `RedisStore` and `PostgresStore` no longer
  use `redis.asyncio` and `psycopg.AsyncConnection`, so `close` no longer raises `RuntimeError` after
  async calls, and cancelling an async call no longer stops its command.
- The async methods of `RedisStore` run at most as many commands at once as the default executor of
  the event loop has threads, instead of one per connection of the client.
- `persista.store.loop_clients` (`LoopClients`) is removed.
- A custom store no longer has async primitives: `_aget_many`, `_aput_many`, `_aupdate`,
  `_adelete_many`, `_aclear`, `_acount`, `_acontains_many`, `_aiter_batches`,
  `_aiter_key_batches`, `_afilter`, `_aclose`, `_check_close` and `_close_in_event_loop` are
  removed. Implement the sync primitives.

### URIs

Stores have no URI any more. `to_uri`, `from_uri`, `store_from_uri`, `register_scheme`,
`persista.store.uri`, `persista.store.registry`, `encode_sql_uri` and `decode_sql_uri` are removed.
Configure a store with `resolve_object` of `coola.factory`, or with its constructor:

```python
from coola.factory import resolve_object
from persista.store import BaseStore

config = {"_target_": "persista.store.RedisStore", "url": url, "namespace": "documents"}
store = resolve_object(config, cls=BaseStore)
```

`read_only` is an option of every store, and a write to a read-only store raises
`PermissionError`, not `sqlite3.OperationalError`, `duckdb.InvalidInputException` or
`lmdb.ReadonlyError`. A custom store passes `read_only` to `BaseStore.__init__`.

### Custom Stores

A subclass of `BaseStore` no longer implements the public methods. It calls `super().__init__()`,
implements the primitives, which receive
checked keys and encoded payloads. A faster `filter` is written in `_iter_candidates(fields)`, which
replaces `_filter_candidates` and `_filter(fields, select)`: it yields batches of payloads, and
`filter` applies the predicate. On a backend that is not thread-safe, `filter` now holds the lock
for the whole scan, not for one batch at a time. See [writing a custom
store](uguide/store.md#writing-a-custom-store).

## Factories

All the factory classes (`persista.store.factory`, `persista.cache.factory`,
`persista.record.store.factory`) and the functions `resolve_store`, `resolve_cache` and
`resolve_record_store` are removed. Use `resolve_object` of `coola.factory`, or the constructors. A
configuration that names a removed class fails with `ImportError`, and a nested configuration is not
built: build the store first.

```pycon
>>> from coola.factory import resolve_object
>>> from persista.cache import Cache
>>> from persista.store import BaseStore
>>> store = resolve_object(  # resolve_store(config)
...     {"_target_": "persista.store.SQLiteStore", "database": ":memory:"}, cls=BaseStore
... )
>>> cache = resolve_object(  # resolve_cache(config)
...     {"_target_": "persista.cache.Cache", "store": store}, cls=Cache
... )

```

## Cache

| Removed or changed                                     | Replacement                                                   |
| ------------------------------------------------------ | ------------------------------------------------------------- |
| `try_get(key)`                                         | `get(key, MISSING)`, compared with `is MISSING`               |
| `try_get_many(keys)`                                   | `get_many(keys)`, which returns the hits only                 |
| `get_many(keys, default=d)`                            | `{key: hits.get(key, d) for key in keys}`                     |
| `contains_many(keys)`                                  | `[key in hits for key in keys]`, with `hits = get_many(keys)` |
| `get_or_compute(key, fn, args, kwargs)`                | `get_or_compute(key, functools.partial(fn, ...))`             |
| `amemoize`, `async_cached`                             | `memoize`, `cached`, which also decorate `async def`          |
| `strategy=`, `ignore_non_serializable=`                | `ignore=("name",)` or `key=function`                          |
| `default_ttl` and `ttl` given by position              | keyword arguments                                             |
| `persista.cache.utils` (`make_key`, the split helpers) | `ignore=`, `key=`; `persista.utils.canonical.hash_canonical`  |
| `resolve_cache`, `persista.cache.factory`              | [`resolve_object`](#factories)                                |

```pycon
>>> from functools import partial
>>> from persista.cache import MISSING, Cache
>>> with Cache(default_ttl=60) as cache:
...     cache.set("a", None, ttl=None)
...     cache.get("a", MISSING) is MISSING  # try_get
...     hits = cache.get_many(["a", "b"])
...     print(hits)
...     print({key: hits.get(key, 0) for key in ["a", "b"]})  # get_many with a default
...     print([key in hits for key in ["a", "b"]])  # contains_many
...     cache.get_or_compute("square", partial(pow, 3, 2))
...
...     @cache.memoize(ignore=("client",))
...     def greet(name, client=None):
...         return f"hello {name}"
...
...     greet("Ann", client=object())
False
{'a': None}
{'a': None, 'b': 0}
[True, False]
9
'hello Ann'

```

Behaviour changes:

- The arguments of a memoized call, defaults included, must be of the types of the [canonical
  encoding](uguide/cache.md#the-key-of-a-call): an object of another type raises `TypeError` unless
  its parameter is in `ignore`, or `key` is given. A method, bound or not, needs one of the two. An
  argument is never dropped silently.
- A key contains the module of the function. `f(1)` and `f(a=1)` share a result; a list and a tuple
  do not. A lambda or a closure needs `key` (it raised nothing before and could return the result of
  another function), and a generator function raises `TypeError`.
- `get`, `get_many` and `contains` no longer delete the expired entries that they read: they never
  write to the store.
- `Cache.purge` and `apurge` delete the expired entries.
- An entry that cannot be decoded is a miss of `get`, `get_many`, `contains` and `get_or_compute`,
  with a warning: it raised before. `purge` and `apurge` delete it, and count it.
- `purge` and `apurge` of a read-only cache always raise `PermissionError`, also when there is
  nothing to delete.
- The default cache, of `Cache()` and of `get_cache()`, pickles its values instead of copying them,
  so a value that cannot be pickled raises. It is created by the first call of `get_cache()`.
- The default cache of `get_cache()` purges its expired entries from time to time: a write sometimes
  reads the whole cache. `Cache(auto_purge=True)` does the same, and is off by default.
- An error of an automatic purge no longer makes the write that triggered it raise: it is logged as
  a warning. `purge` and `apurge` still raise.
- `get_or_compute` and `aget_or_compute` on a read-only store return the computed value without
  writing it. They raised `PermissionError` after calling the function.
- A `NaN` TTL raises `ValueError`, an infinite one means that the entry never expires, and the bulk
  methods raise on a closed cache also with an empty input.

## Records

| Removed or changed                                                           | Replacement                                  |
| ---------------------------------------------------------------------------- | -------------------------------------------- |
| `InMemoryRecordStore()`                                                      | `RecordStore(InMemoryStore())`               |
| `SQLiteRecordStore(database)`, `DuckDBRecordStore(database)`                 | `RecordStore(SQLiteStore(database))`, ...    |
| `TypedSQLiteRecordStore`, `TypedDuckDBRecordStore`                           | `RecordStore` over a JSON store              |
| `BaseRecordStore`                                                            | `RecordStore`                                |
| `persista.record.store.check_is_open`                                        | `persista.store.validation.validate_is_open` |
| `check_is_closed`                                                            | `not store.closed`                           |
| `resolve_record_store`, `persista.record.store.factory`                      | [`resolve_object`](#factories)               |
| `compute_value_frequency(..., hll_precision=...)`, `distinct_count_estimate` | `distinct_count`, which is exact             |
| `MetadataStats`                                                              | `compute_metadata_stats`                     |

```pycon
>>> from persista.record import Record
>>> from persista.record.analysis import compute_value_frequency
>>> from persista.record.store import RecordStore
>>> from persista.store import InMemoryStore
>>> with RecordStore(InMemoryStore()) as store:  # InMemoryRecordStore()
...     store.set(Record(id="1", metadata={"lang": "en"}))
...     compute_value_frequency(store.values())
{'lang': {'top_values': [('en', 1)], 'distinct_count': 1}}

```

Behaviour changes:

- `Record.from_metadata` derives the id from the canonical encoding, so **the same metadata gets a
  new id**. It tells `1`, `"1"` and `True` apart; `1` and `1.0` are one value, and so are a list
  and a tuple, or a set and a frozenset.
- `Record.__eq__` compares the metadata in the same way: `True` no longer equals `1`, and two
  records that hold `NaN` are not equal (a record is still equal to itself).
- `from_metadata` and the analyses that compare values raise `TypeError` for a `datetime`, a
  `Decimal`, a subclass of a built-in type or another object, and `ValueError` for `NaN`. Invalid
  parameters of an analysis raise `ValueError`.
- `filter_by_metadata(records, key, None)` also keeps the records without the key, and `True` no
  longer matches `1`. A `str` or `bytes` given as the accepted values of
  `filter_by_metadata_values` raises `TypeError`, instead of being read as its characters: give
  `["abc"]` to accept one value.
- A `Record` can be hashed, pickled and copied.
- `RecordStore` has a `read_only` property, as a store does.
- `RecordStore.set_many` resolves the records of one list that share an `id` with `on_conflict`.
  `filter` has the [semantics of the stores](#filtering).
- These arguments are keyword-only: `lower` and `upper` of `filter_by_metadata_range`, `seed` of
  `generate_fake_records`, `n_sample_values` of `compute_metadata_stats`, and `batch_size` of
  `RecordStore`.
- `persista.record.analysis` can be imported without `rich`, which only
  `print_metadata_stats_report` needs.
- `None` is an absent value for `sort_by_metadata`, which places these records with the ones without
  the key (or removes them with `keep_missing=False`), and for `filter_by_metadata_range`, which
  excludes them: both raised `TypeError` before, except for a range without bounds, which kept them.
- `NaN` is not ordered: `filter_by_metadata_range` excludes it (it was kept in every range), and
  `sort_by_metadata` places it with the missing values.
- `print_metadata_stats_report` shows the title, the keys and the type names as they are: rich markup
  in them is no longer interpreted.

## HTTP

`HttpClient`, `AsyncHttpClient` and the module functions of `persista.http.httpx` (`send_request`,
`get_response`, `post_response`, `put_response`, `patch_response`, `delete_response` and their
`_async` versions) are removed. `persista.http.requests` is removed too, with `fetch_response`, the
`requests` extra and `check_requests`/`is_requests_available`, and so are `create_session`, the
`backoff_factor` argument and the `urllib3` extra, with `check_urllib3`, `is_urllib3_available` and
the `urllib3` marks. Use a plain `httpx` client with the
[transports](uguide/http.md):

| Old                                             | New                                                                            |
| ----------------------------------------------- | ------------------------------------------------------------------------------ |
| `HttpClient()`                                  | `httpx.Client(transport=RetryTransport(httpx.HTTPTransport()))`                |
| `HttpClient(cache=cache)`                       | `CacheTransport(RetryTransport(httpx.HTTPTransport()), cache=cache)`           |
| `HttpClient(httpx.Client(base_url=..., ...))`   | `httpx.Client(base_url=..., transport=...)`                                    |
| `AsyncHttpClient()`                             | `httpx.AsyncClient(transport=AsyncRetryTransport(httpx.AsyncHTTPTransport()))` |
| `HttpClient(max_retries=5, max_delay=10)`       | `RetryTransport(..., policy=RetryPolicy(max_retries=5, max_delay=10))`         |
| `client.get(url, max_retries=0)`                | `client.get(url, extensions={"persista_retry": RetryPolicy(max_retries=0)})`   |
| `HttpClient(cacheable_methods={"GET", "HEAD"})` | `CacheTransport(..., cacheable_methods=("GET", "HEAD"))`                       |

```pycon
>>> import httpx
>>> from persista.http.httpx import RetryTransport
>>> server = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
>>> with httpx.Client(transport=RetryTransport(server), timeout=10) as client:
...     response = client.get("https://example.com")  # HttpClient(...).get(url)
...     response.raise_for_status().json()
{'ok': True}

```

Behaviour changes:

- A 4xx or 5xx response no longer raises: call `raise_for_status`, as with `httpx`.
- `httpx` ignores the proxy environment variables when a transport is given. Proxies, `verify` and
  `http2` are options of the inner transport.
- A request with `auth` or credentials in its URL is now cached, under a key that contains its
  `Authorization` header. So are the requests of a client with event hooks, and the calls with
  `extensions`.
- The cached statuses are 2xx, 301 and 308 (only 2xx before). A response with `Set-Cookie` is not
  cached. A temporary redirect is sent again on every call, and only its target is cached.
- A response from the cache has the URL, the `history`, the repeated headers and the raw body of
  the original. The entries written by the old clients are never hit again.
- On a miss that can be cached, the whole body is read, also inside `client.stream`.
- `CacheTransport`, `AsyncCacheTransport` and `build_cache_key` take a new keyword-only
  `ignore_headers`: see [ignored headers](uguide/http.md#ignored-headers).
- `persista.http.retry.validate_max_retries` and `validate_max_delay` are removed (use
  `coola.validation`), and `normalize_status_codes` is private: give the values to `RetryPolicy`.
- `RetryPolicy.replace` is removed: build a `RetryPolicy` with the values that you want.
- A request is not retried when `Retry-After` exceeds `max_delay` (the response is returned): it was
  retried after `max_delay`. The exponential delay is now random, between one half and the whole of
  `2 ** (n - 1)` seconds, and `RetryPolicy.get_delay` returns `None` for a request that must not be
  retried.
- An error raised while the body of a response is read is not retried.
- Only the idempotent methods are retried by default, also after a connection error: a `POST` or a
  `PATCH` request is sent once. Add them with `retry_methods`.
- `Retry-After` accepts a date; a negative number or a past date gives no delay.
