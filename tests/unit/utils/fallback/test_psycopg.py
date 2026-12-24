from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from persista.utils.fallback.psycopg import psycopg

if TYPE_CHECKING:
    from collections.abc import Callable

#############################
#     Tests for psycopg     #
#############################


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(psycopg.connect, id="psycopg.connect"),
        pytest.param(psycopg.conninfo.conninfo_to_dict, id="psycopg.conninfo.conninfo_to_dict"),
        pytest.param(psycopg.sql.SQL, id="psycopg.sql.SQL"),
        pytest.param(psycopg.errors.DeadlockDetected, id="psycopg.errors.DeadlockDetected"),
    ],
)
def test_psycopg_stand_in_raises(call: Callable[[], object]) -> None:
    with pytest.raises(RuntimeError, match=r"'psycopg' package is required but not installed"):
        call()
