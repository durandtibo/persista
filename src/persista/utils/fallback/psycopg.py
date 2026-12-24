r"""Provide a stand-in for ``psycopg``, used when it cannot be
imported."""

from __future__ import annotations

__all__ = ["psycopg"]

from coola.utils.fallback.factory import make_fake_class, make_fake_function, make_fake_module

_conninfo = make_fake_module(
    "psycopg.conninfo",
    conninfo_to_dict=make_fake_function("psycopg"),
)
_errors = make_fake_module(
    "psycopg.errors",
    DeadlockDetected=make_fake_class("psycopg"),
    SerializationFailure=make_fake_class("psycopg"),
)
_isolation = make_fake_module(
    "psycopg.IsolationLevel",
    READ_COMMITTED=object(),
)
psycopg = make_fake_module(
    "psycopg",
    Connection=make_fake_class("psycopg"),
    Error=make_fake_class("psycopg"),
    ProgrammingError=make_fake_class("psycopg"),
    connect=make_fake_function("psycopg"),
    conninfo=_conninfo,
    errors=_errors,
    IsolationLevel=_isolation,
)
