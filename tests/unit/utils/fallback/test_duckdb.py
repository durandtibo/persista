from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from persista.utils.fallback.duckdb import duckdb

if TYPE_CHECKING:
    from collections.abc import Callable

############################
#     Tests for duckdb     #
############################


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(duckdb.connect, id="duckdb.connect"),
    ],
)
def test_duckdb_stand_in_raises(call: Callable[[], object]) -> None:
    with pytest.raises(RuntimeError, match=r"'duckdb' package is required but not installed"):
        call()
