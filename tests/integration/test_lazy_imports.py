r"""Check that importing a subpackage of ``persista`` imports no optional
library, and that a store imports its driver only when it is imported.

Each check runs in a fresh interpreter, because ``sys.modules`` keeps
what the other tests have imported.
"""

from __future__ import annotations

import asyncio
import json
import pkgutil
import sys
from typing import TYPE_CHECKING

import pytest

import persista
from persista.testing.fixtures import (
    duckdb_available,
    lmdb_available,
    psycopg_available,
    redis_available,
    rich_available,
)

if TYPE_CHECKING:
    from pathlib import Path

OPTIONAL_LIBRARIES = (
    "duckdb",
    "faker",
    "httpx",
    "lmdb",
    "psycopg",
    "redis",
    "requests",
    "rich",
    "urllib3",
)

# persista.testing needs pytest.
EXCLUDED = {"persista.testing"}

SUBPACKAGES = sorted(
    module.name
    for module in pkgutil.walk_packages(persista.__path__, "persista.")
    if module.ispkg and module.name not in EXCLUDED
)


async def imported_libraries(code: str) -> list[str]:
    r"""Run some code in a new interpreter, and return the optional
    libraries that it imported."""
    script = (
        f"import json, sys\n{code}\n"
        f"print(json.dumps([name for name in {OPTIONAL_LIBRARIES!r} if name in sys.modules]))"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-c",
        script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, errors = await process.communicate()
    if process.returncode:
        raise RuntimeError(errors.decode())
    return json.loads(output)


##########################
#     Lazy imports     #
##########################


def test_subpackages() -> None:
    assert {"persista.store", "persista.record.analysis", "persista.http.httpx"} <= set(SUBPACKAGES)


@pytest.mark.parametrize("subpackage", SUBPACKAGES)
async def test_import_subpackage_imports_no_optional_library(subpackage: str) -> None:
    assert await imported_libraries(f"import {subpackage}") == []


STORES = [
    pytest.param("DuckDBStore", "duckdb", id="duckdb", marks=duckdb_available),
    pytest.param("LmdbStore", "lmdb", id="lmdb", marks=lmdb_available),
    pytest.param("RedisStore", "redis", id="redis", marks=redis_available),
    pytest.param("PostgresStore", "psycopg", id="postgres", marks=psycopg_available),
]


@pytest.mark.parametrize(("store", "library"), STORES)
async def test_import_of_a_store_imports_its_driver(store: str, library: str) -> None:
    assert await imported_libraries(f"from persista.store import {store}") == [library]


@pytest.mark.parametrize(("store", "library"), STORES)
async def test_import_of_a_store_without_its_driver(store: str, library: str) -> None:
    # None in sys.modules makes the import of the library fail.
    code = f"""import sys
sys.modules[{library!r}] = None
from persista.store import {store}
del sys.modules[{library!r}]"""
    assert await imported_libraries(code) == []


async def test_library_that_fails_to_import_counts_as_missing(tmp_path: Path) -> None:
    (tmp_path / "redis.py").write_text("raise OSError('missing shared library')\n")
    code = f"""import sys
sys.path.insert(0, {str(tmp_path)!r})
from persista.store import RedisStore
from persista.utils.imports import is_redis_available
assert not is_redis_available()
try:
    RedisStore()
except RuntimeError as error:
    assert "'redis' package is required" in str(error)
else:
    raise AssertionError"""
    assert await imported_libraries(code) == []


async def test_in_memory_and_sqlite_stores_import_no_optional_library() -> None:
    code = (
        "from persista.store import InMemoryStore, SQLiteStore\n"
        "for store in (InMemoryStore(), SQLiteStore()):\n"
        "    with store:\n"
        "        store.set('a', {})\n"
        "        store.filter(a=1)\n"
        "        repr(store)"
    )
    assert await imported_libraries(code) == []


ANALYSES = """from persista.record import Record
from persista.record.analysis import compute_metadata_stats
stats = compute_metadata_stats([Record(id="a", metadata={"x": "[bold]"})])
"""


async def test_analyses_import_no_optional_library() -> None:
    assert await imported_libraries(ANALYSES) == []


@rich_available
async def test_print_metadata_stats_report_imports_rich() -> None:
    code = f"""{ANALYSES}from persista.record.analysis import print_metadata_stats_report
import io
from contextlib import redirect_stdout
with redirect_stdout(io.StringIO()):
    print_metadata_stats_report(stats)"""
    assert await imported_libraries(code) == ["rich"]


async def test_analyses_work_without_rich() -> None:
    # None in sys.modules makes the import of rich fail.
    code = f"""import sys
sys.modules["rich"] = None
{ANALYSES}from persista.record.analysis import print_metadata_stats_report
del sys.modules["rich"]"""
    assert await imported_libraries(code) == []
