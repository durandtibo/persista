r"""Provide a stand-in for ``httpx``, used when it cannot be
imported."""

from __future__ import annotations

__all__ = ["httpx"]

from coola.utils.fallback.factory import make_fake_class, make_fake_module

httpx = make_fake_module(
    "httpx",
    AsyncClient=make_fake_class("httpx"),
    Client=make_fake_class("httpx"),
    Headers=make_fake_class("httpx"),
    HTTPStatusError=make_fake_class("httpx"),
    LocalProtocolError=make_fake_class("httpx"),
    MockTransport=make_fake_class("httpx"),
    Request=make_fake_class("httpx"),
    RequestNotRead=make_fake_class("httpx"),
    Response=make_fake_class("httpx"),
    TransportError=make_fake_class("httpx"),
    UnsupportedProtocol=make_fake_class("httpx"),
    URL=make_fake_class("httpx"),
    USE_CLIENT_DEFAULT=object(),
)
