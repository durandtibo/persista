r"""Provide a stand-in for ``httpx``, used when it cannot be
imported."""

from __future__ import annotations

__all__ = ["httpx"]

from coola.utils.fallback.factory import make_fake_class, make_fake_module

httpx = make_fake_module(
    "httpx",
    AsyncBaseTransport=make_fake_class("httpx"),
    AsyncByteStream=make_fake_class("httpx"),
    BaseTransport=make_fake_class("httpx"),
    ByteStream=make_fake_class("httpx"),
    LocalProtocolError=make_fake_class("httpx"),
    Request=make_fake_class("httpx"),
    Response=make_fake_class("httpx"),
    SyncByteStream=make_fake_class("httpx"),
    TransportError=make_fake_class("httpx"),
    UnsupportedProtocol=make_fake_class("httpx"),
)
