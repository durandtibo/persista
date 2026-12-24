r"""Contain httpx utilities."""

from __future__ import annotations

__all__ = ["AsyncCacheTransport", "AsyncRetryTransport", "CacheTransport", "RetryTransport"]

from typing import TYPE_CHECKING

from coola.utils.imports import lazy_exports

# The transports import httpx, so they are imported when they are used.
if TYPE_CHECKING:
    from persista.http.httpx.cache_transport import AsyncCacheTransport, CacheTransport
    from persista.http.httpx.retry_transport import AsyncRetryTransport, RetryTransport

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "AsyncCacheTransport": "persista.http.httpx.cache_transport",
        "AsyncRetryTransport": "persista.http.httpx.retry_transport",
        "CacheTransport": "persista.http.httpx.cache_transport",
        "RetryTransport": "persista.http.httpx.retry_transport",
    },
    globals(),
)
