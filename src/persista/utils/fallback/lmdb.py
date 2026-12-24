r"""Provide a stand-in for ``lmdb``, used when it cannot be imported."""

from __future__ import annotations

__all__ = ["lmdb"]

from coola.utils.fallback.factory import make_fake_class, make_fake_function, make_fake_module

lmdb = make_fake_module(
    "lmdb",
    Environment=make_fake_class("lmdb"),
    Error=make_fake_class("lmdb"),
    open=make_fake_function("lmdb"),
)
