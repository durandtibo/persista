from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from persista.utils.fallback.httpx import httpx

if TYPE_CHECKING:
    from collections.abc import Callable

###########################
#     Tests for httpx     #
###########################


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(httpx.BaseTransport, id="httpx.BaseTransport"),
        pytest.param(httpx.ByteStream, id="httpx.ByteStream"),
    ],
)
def test_httpx_stand_in_raises(call: Callable[[], object]) -> None:
    with pytest.raises(RuntimeError, match=r"'httpx' package is required but not installed"):
        call()
