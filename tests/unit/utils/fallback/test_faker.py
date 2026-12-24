from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from persista.utils.fallback.faker import faker

if TYPE_CHECKING:
    from collections.abc import Callable

###########################
#     Tests for faker     #
###########################


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(faker.Faker, id="faker.Faker"),
    ],
)
def test_faker_stand_in_raises(call: Callable[[], object]) -> None:
    with pytest.raises(RuntimeError, match=r"'faker' package is required but not installed"):
        call()
