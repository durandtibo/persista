from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from persista.utils.fallback.requests import requests

if TYPE_CHECKING:
    from collections.abc import Callable

##############################
#     Tests for requests     #
##############################


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(requests.Session, id="requests.Session"),
        pytest.param(requests.exceptions.Timeout, id="requests.exceptions.Timeout"),
    ],
)
def test_requests_stand_in_raises(call: Callable[[], object]) -> None:
    with pytest.raises(RuntimeError, match=r"'requests' package is required but not installed"):
        call()
