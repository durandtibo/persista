r"""Provide a stand-in for ``rich``, used when it cannot be imported."""

from __future__ import annotations

__all__ = ["rich", "rich_console", "rich_markup", "rich_panel", "rich_table", "rich_text"]

from coola.utils.fallback.factory import make_fake_class, make_fake_function, make_fake_module

rich_console = make_fake_module(
    "rich.console",
    Console=make_fake_class("rich"),
    Group=make_fake_class("rich"),
)
rich_markup = make_fake_module(
    "rich.markup",
    escape=make_fake_function("rich"),
)
rich_panel = make_fake_module(
    "rich.panel",
    Panel=make_fake_class("rich"),
)
rich_table = make_fake_module(
    "rich.table",
    Table=make_fake_class("rich"),
)
rich_text = make_fake_module(
    "rich.text",
    Text=make_fake_class("rich"),
)
rich = make_fake_module(
    "rich",
    get_console=make_fake_function("rich"),
    console=rich_console,
    markup=rich_markup,
    panel=rich_panel,
    table=rich_table,
    text=rich_text,
)
