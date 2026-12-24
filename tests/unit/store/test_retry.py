from __future__ import annotations

import pytest

from persista.store.retry import retry_delay

MODULE = "persista.store.retry"


#################################
#     Tests for retry_delay     #
#################################


@pytest.mark.parametrize(
    ("attempt", "limit"), [(0, 0.001), (1, 0.002), (3, 0.008), (7, 0.1), (100, 0.1)]
)
def test_retry_delay_maximum(monkeypatch: pytest.MonkeyPatch, attempt: int, limit: float) -> None:
    monkeypatch.setattr(f"{MODULE}.secrets.randbelow", lambda bound: bound - 1)
    assert retry_delay(attempt) == limit


def test_retry_delay_minimum(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f"{MODULE}.secrets.randbelow", lambda _bound: 0)
    assert retry_delay(5) == 0.0
