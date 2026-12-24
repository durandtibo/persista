from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from persista.utils.fallback.lmdb import lmdb

if TYPE_CHECKING:
    from collections.abc import Callable

##########################
#     Tests for lmdb     #
##########################


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lmdb.open, id="lmdb.open"),
    ],
)
def test_lmdb_stand_in_raises(call: Callable[[], object]) -> None:
    with pytest.raises(RuntimeError, match=r"'lmdb' package is required but not installed"):
        call()
