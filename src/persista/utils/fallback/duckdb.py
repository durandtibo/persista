r"""Provide a stand-in for ``duckdb``, used when it cannot be
imported."""

from __future__ import annotations

__all__ = ["duckdb"]

from coola.utils.fallback.factory import make_fake_class, make_fake_function, make_fake_module

duckdb = make_fake_module(
    "duckdb",
    connect=make_fake_function("duckdb"),
    DuckDBPyConnection=make_fake_class("duckdb"),
    Error=make_fake_class("duckdb"),
    InvalidInputException=make_fake_class("duckdb"),
    TransactionException=make_fake_class("duckdb"),
)
