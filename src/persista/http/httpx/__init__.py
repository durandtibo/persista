r"""Contain httpx utilities."""

from __future__ import annotations

__all__ = ["AsyncHttpClient", "HttpClient"]

from typing import TYPE_CHECKING

from coola.utils.imports import lazy_exports

# The clients import httpx, so they are imported when they are used.
if TYPE_CHECKING:
    from persista.http.httpx.client import AsyncHttpClient, HttpClient

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "AsyncHttpClient": "persista.http.httpx.client",
        "HttpClient": "persista.http.httpx.client",
    },
    globals(),
)
