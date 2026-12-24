from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from persista.utils.fallback.redis import redis

if TYPE_CHECKING:
    from collections.abc import Callable

###########################
#     Tests for redis     #
###########################


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(redis.Redis, id="redis.Redis"),
        pytest.param(redis.asyncio.Redis, id="redis.asyncio.Redis"),
        pytest.param(redis.exceptions.NoPermissionError, id="redis.exceptions.NoPermissionError"),
    ],
)
def test_redis_stand_in_raises(call: Callable[[], object]) -> None:
    with pytest.raises(RuntimeError, match=r"'redis' package is required but not installed"):
        call()
