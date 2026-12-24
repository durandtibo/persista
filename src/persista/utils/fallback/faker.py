r"""Provide a stand-in for ``faker``, used when it cannot be
imported."""

from __future__ import annotations

__all__ = ["faker"]

from coola.utils.fallback.factory import make_fake_class, make_fake_module

faker = make_fake_module(
    "faker",
    Faker=make_fake_class("faker"),
)
