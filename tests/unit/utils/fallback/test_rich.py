from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from persista.utils.fallback.rich import rich

if TYPE_CHECKING:
    from collections.abc import Callable

##########################
#     Tests for rich     #
##########################


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(rich.get_console, id="rich.get_console"),
        pytest.param(rich.console.Console, id="rich.console.Console"),
        pytest.param(rich.markup.escape, id="rich.markup.escape"),
        pytest.param(rich.panel.Panel, id="rich.panel.Panel"),
        pytest.param(rich.table.Table, id="rich.table.Table"),
        pytest.param(rich.text.Text, id="rich.text.Text"),
    ],
)
def test_rich_stand_in_raises(call: Callable[[], object]) -> None:
    with pytest.raises(RuntimeError, match=r"'rich' package is required but not installed"):
        call()
