r"""Provide a stand-in for ``requests``, used when it cannot be
imported."""

from __future__ import annotations

__all__ = ["requests"]

from coola.utils.fallback.factory import make_fake_class, make_fake_module

_exceptions = make_fake_module(
    "requests.exceptions",
    ChunkedEncodingError=make_fake_class("requests"),
    ConnectionError=make_fake_class("requests"),
    Timeout=make_fake_class("requests"),
)
requests = make_fake_module(
    "requests",
    Response=make_fake_class("requests"),
    Session=make_fake_class("requests"),
    exceptions=_exceptions,
)
