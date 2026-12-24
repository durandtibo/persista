r"""Provide ``httpx`` transports that serve responses from a cache."""

from __future__ import annotations

__all__ = [
    "CACHE_EXTENSION",
    "AsyncCacheTransport",
    "CacheTransport",
    "aread_raw_body",
    "build_cache_key",
    "entry_to_response",
    "is_cacheable_request",
    "is_cacheable_response",
    "normalize_header_names",
    "read_raw_body",
    "response_to_entry",
]

import base64
import logging
from typing import TYPE_CHECKING, Any

from persista.http.retry import normalize_methods
from persista.utils.canonical import hash_canonical
from persista.utils.imports import check_httpx, is_httpx_available
from persista.utils.url import redact_url_credentials

if TYPE_CHECKING or is_httpx_available():
    import httpx
else:  # pragma: no cover
    from persista.utils.fallback.httpx import httpx

if TYPE_CHECKING:
    from collections.abc import Iterable

    from persista.cache.cache import Cache

logger: logging.Logger = logging.getLogger(__name__)

CACHE_EXTENSION: str = "persista_cache"
"""The name of the request extension that, set to ``False``, sends one
request without the cache."""

# The redirects that are permanent. A temporary one is asked again.
_PERMANENT_REDIRECTS = frozenset({301, 308})


def is_cacheable_request(request: httpx.Request, *, cacheable_methods: frozenset[str]) -> bool:
    r"""Indicate whether the response of a request can be cached.

    Args:
        request: The request.
        cacheable_methods: The methods, in upper case, whose responses
            are cached.

    Returns:
        ``True`` if the method is cacheable, the request does not have
        the extension ``persista_cache`` set to ``False``, and its body
        is not a one-shot stream.

    Example:
        ```pycon
        >>> import httpx
        >>> from persista.http.httpx.cache_transport import is_cacheable_request
        >>> request = httpx.Request("GET", "https://example.com")
        >>> is_cacheable_request(request, cacheable_methods=frozenset({"GET"}))
        True

        ```
    """
    return (
        request.method in cacheable_methods
        and request.extensions.get(CACHE_EXTENSION, True)
        and isinstance(request.stream, httpx.ByteStream)
    )


def is_cacheable_response(response: httpx.Response) -> bool:
    r"""Indicate whether a response can be cached.

    Args:
        response: The response.

    Returns:
        ``True`` for a 2xx status, a 301 or a 308, if the response does
        not set a cookie (a hit must not apply an old one).

    Example:
        ```pycon
        >>> import httpx
        >>> from persista.http.httpx.cache_transport import is_cacheable_response
        >>> is_cacheable_response(httpx.Response(200)), is_cacheable_response(httpx.Response(302))
        (True, False)

        ```
    """
    return (
        response.is_success or response.status_code in _PERMANENT_REDIRECTS
    ) and "set-cookie" not in response.headers


def normalize_header_names(names: Iterable[str], *, name: str) -> frozenset[str]:
    r"""Validate a collection of header names and convert them to lower
    case.

    Args:
        names: The names. An iterable is consumed once.
        name: The name of the argument, shown in the error messages.

    Returns:
        The names in lower case, as a ``frozenset``.

    Raises:
        TypeError: If ``names`` is a ``str`` (a collection with one name is
            expected) or is not an iterable of ``str``.

    Example:
        ```pycon
        >>> from persista.http.httpx.cache_transport import normalize_header_names
        >>> sorted(normalize_header_names(["X-Request-ID", "traceparent"], name="ignore_headers"))
        ['traceparent', 'x-request-id']

        ```
    """
    # The checks are those of a collection of methods.
    return frozenset(item.lower() for item in normalize_methods(names, name=name))


def read_raw_body(response: httpx.Response) -> bytes:
    r"""Read the body of the response of a sync transport as it was sent,
    without decoding it, and close the response.

    Args:
        response: The response, as a transport returns it.

    Returns:
        The raw body.

    Raises:
        TypeError: If the body of the response is not a sync stream.
        httpx.TransportError: If the body cannot be read.

    Example:
        ```pycon
        >>> import httpx
        >>> from persista.http.httpx.cache_transport import read_raw_body
        >>> read_raw_body(httpx.Response(200, content=b"ok"))
        b'ok'

        ```
    """
    if not isinstance(response.stream, httpx.SyncByteStream):
        msg = "A sync transport must return a response with a sync stream"
        raise TypeError(msg)
    try:
        return b"".join(response.stream)
    finally:
        response.close()


async def aread_raw_body(response: httpx.Response) -> bytes:
    r"""Async equivalent of :func:`read_raw_body`, for the response of an
    async transport.

    Args:
        response: The response, as an async transport returns it.

    Returns:
        The raw body.

    Raises:
        TypeError: If the body of the response is not an async stream.
        httpx.TransportError: If the body cannot be read.
    """
    if not isinstance(response.stream, httpx.AsyncByteStream):
        msg = "An async transport must return a response with an async stream"
        raise TypeError(msg)
    try:
        return b"".join([chunk async for chunk in response.stream])
    finally:
        await response.aclose()


def build_cache_key(request: httpx.Request, *, ignore_headers: Iterable[str] = ()) -> str:
    r"""Derive the cache key of a request.

    Args:
        request: The request, as the transport receives it, so with the
            final URL and all the headers. Its body must not be a
            one-shot stream.
        ignore_headers: The names (case-insensitive) of the headers that
            are not part of the key.

    Returns:
        A hash of the method, the URL, the headers that are not ignored
        (their names are case-insensitive) and the body.

    Raises:
        TypeError: If ``ignore_headers`` has a wrong type.

    Example:
        ```pycon
        >>> import httpx
        >>> from persista.http.httpx.cache_transport import build_cache_key
        >>> first = httpx.Request("GET", "https://example.com", headers={"X-A": "1"})
        >>> second = httpx.Request("GET", "https://example.com", headers={"x-a": "1"})
        >>> build_cache_key(first) == build_cache_key(second)
        True
        >>> third = httpx.Request("GET", "https://example.com", headers={"X-A": "2"})
        >>> build_cache_key(first, ignore_headers=("x-a",)) == build_cache_key(
        ...     third, ignore_headers=("x-a",)
        ... )
        True

        ```
    """
    ignored = normalize_header_names(ignore_headers, name="ignore_headers")
    headers = [
        (lower, value)
        for name, value in request.headers.raw
        if (lower := name.lower()).decode("latin-1") not in ignored
    ]
    return hash_canonical(
        (
            "persista.http.httpx.transport",
            request.method,
            str(request.url),
            headers,
            request.read(),
        )
    )


def response_to_entry(response: httpx.Response, content: bytes) -> dict[str, Any]:
    r"""Convert a response to a cache entry that any codec can keep.

    Args:
        response: The response.
        content: The raw body of the response, as the server sent it (not
            decoded).

    Returns:
        A dict with the status code, the list of header pairs (decoded as
        Latin-1, which keeps every byte) and the body in base64.

    Example:
        ```pycon
        >>> import httpx
        >>> from persista.http.httpx.cache_transport import response_to_entry
        >>> response_to_entry(httpx.Response(200, headers={"a": "1"}), b"ok")
        {'status_code': 200, 'headers': [['a', '1']], 'content': 'b2s='}

        ```
    """
    return {
        "status_code": response.status_code,
        "headers": [
            [name.decode("latin-1"), value.decode("latin-1")]
            for name, value in response.headers.raw
        ],
        "content": base64.b64encode(content).decode("ascii"),
    }


def entry_to_response(
    entry: dict[str, Any], *, extensions: dict[str, Any] | None = None
) -> httpx.Response:
    r"""Build the response of a cache entry.

    Args:
        entry: An entry made by :func:`response_to_entry`.
        extensions: The extensions of the response, such as the HTTP
            version of the server.

    Returns:
        A response whose body is not read yet, so that it can be read or
        streamed like the one of a server.

    Example:
        ```pycon
        >>> from persista.http.httpx.cache_transport import entry_to_response
        >>> entry = {"status_code": 200, "headers": [["a", "1"]], "content": "b2s="}
        >>> response = entry_to_response(entry)
        >>> response.read()
        b'ok'

        ```
    """
    return httpx.Response(
        status_code=entry["status_code"],
        headers=[
            (name.encode("latin-1"), value.encode("latin-1")) for name, value in entry["headers"]
        ],
        stream=httpx.ByteStream(base64.b64decode(entry["content"])),
        extensions=extensions,
    )


class CacheTransport(httpx.BaseTransport):
    r"""A transport that serves responses from a cache.

    It wraps another transport, and is given to an ``httpx.Client``,
    which keeps its whole interface. To also retry the requests, wrap a
    :class:`~persista.http.httpx.RetryTransport`::

        CacheTransport(RetryTransport(httpx.HTTPTransport()), cache=cache)

    A transport receives the final request, after the ``base_url``, the
    cookies and the ``auth`` of the client, and one request per redirect.
    A cached response is served only for a request with the same method,
    URL, headers (except those of ``ignore_headers``) and body, so a request authenticated by a header is
    cached under a key that contains it. A request whose body is a
    one-shot stream is not cached, and neither is one with
    ``extensions={"persista_cache": False}``.

    The responses with a 2xx, 301 or 308 status and without a
    ``Set-Cookie`` header are cached. The entry keeps the status, the
    header pairs and the raw body, so a response from the cache is the
    one that the server sent. On a miss that can be cached, the whole
    body is read before the response is returned, also for
    ``client.stream``. ``Cache-Control``, ``ETag`` and ``Vary`` are not
    interpreted. A read-only cache is read and not written.

    Args:
        transport: The transport that sends the requests that are not
            served by the cache. Closing this transport closes it, not
            the cache.
        cache: The cache, which the caller opens and closes.
        cacheable_methods: The HTTP methods (case-insensitive) whose
            responses are cached.
        ignore_headers: The names (case-insensitive) of the headers that
            are not part of the cache key, such as ``x-request-id`` or
            ``traceparent``. They are still sent. Ignoring a header that
            changes the answer serves a wrong response.

    Raises:
        RuntimeError: If the ``httpx`` package is not installed.
        TypeError: If ``cacheable_methods`` or ``ignore_headers`` has a
            wrong type.

    Example:
        ```pycon
        >>> import httpx
        >>> from persista.cache import Cache
        >>> from persista.http.httpx import CacheTransport
        >>> calls = []
        >>> def handler(request):
        ...     calls.append(1)
        ...     return httpx.Response(200, text="ok")
        ...
        >>> with Cache() as cache:
        ...     transport = CacheTransport(httpx.MockTransport(handler), cache=cache)
        ...     with httpx.Client(transport=transport) as client:
        ...         client.get("https://example.com").text
        ...         client.get("https://example.com").text
        ...
        'ok'
        'ok'
        >>> len(calls)
        1

        ```
    """

    def __init__(
        self,
        transport: httpx.BaseTransport,
        *,
        cache: Cache,
        cacheable_methods: Iterable[str] = ("GET",),
        ignore_headers: Iterable[str] = (),
    ) -> None:
        check_httpx()
        self._transport = transport
        self._cache = cache
        self._cacheable_methods = normalize_methods(cacheable_methods, name="cacheable_methods")
        self._ignore_headers = normalize_header_names(ignore_headers, name="ignore_headers")

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        r"""Return the response of a request, from the cache if it can.

        Args:
            request: The request.

        Returns:
            The cached response, or the one of the wrapped transport,
            which is cached if it can be.

        Raises:
            RuntimeError: If the cache is closed and the request can be
                cached.
            httpx.TransportError: If the wrapped transport raises it, or
                if the body of a response to cache cannot be read.
        """
        if not is_cacheable_request(request, cacheable_methods=self._cacheable_methods):
            return self._transport.handle_request(request)
        key = build_cache_key(request, ignore_headers=self._ignore_headers)
        if (entry := self._cache.get(key)) is not None:
            logger.debug(
                "Serving %s %s from cache", request.method, redact_url_credentials(request.url)
            )
            return entry_to_response(entry)
        response = self._transport.handle_request(request)
        if not is_cacheable_response(response):
            return response
        entry = response_to_entry(response, read_raw_body(response))
        if not self._cache.read_only:
            self._cache.set(key, entry)
        return entry_to_response(entry, extensions=response.extensions)

    def close(self) -> None:
        r"""Close the wrapped transport."""
        self._transport.close()


class AsyncCacheTransport(httpx.AsyncBaseTransport):
    r"""Async equivalent of :class:`CacheTransport`, for an
    ``httpx.AsyncClient``.

    It uses the async methods of the cache.

    Args:
        transport: The transport that sends the requests that are not
            served by the cache. Closing this transport closes it, not
            the cache.
        cache: The cache, which the caller opens and closes.
        cacheable_methods: The HTTP methods (case-insensitive) whose
            responses are cached.
        ignore_headers: The names (case-insensitive) of the headers that
            are not part of the cache key, such as ``x-request-id`` or
            ``traceparent``. They are still sent. Ignoring a header that
            changes the answer serves a wrong response.

    Raises:
        RuntimeError: If the ``httpx`` package is not installed.
        TypeError: If ``cacheable_methods`` or ``ignore_headers`` has a
            wrong type.

    Example:
        ```pycon
        >>> import asyncio
        >>> import httpx
        >>> from persista.cache import Cache
        >>> from persista.http.httpx import AsyncCacheTransport
        >>> async def main():
        ...     async with Cache() as cache:
        ...         transport = AsyncCacheTransport(
        ...             httpx.MockTransport(lambda request: httpx.Response(200, text="ok")),
        ...             cache=cache,
        ...         )
        ...         async with httpx.AsyncClient(transport=transport) as client:
        ...             return (await client.get("https://example.com")).text
        ...
        >>> asyncio.run(main())
        'ok'

        ```
    """

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport,
        *,
        cache: Cache,
        cacheable_methods: Iterable[str] = ("GET",),
        ignore_headers: Iterable[str] = (),
    ) -> None:
        check_httpx()
        self._transport = transport
        self._cache = cache
        self._cacheable_methods = normalize_methods(cacheable_methods, name="cacheable_methods")
        self._ignore_headers = normalize_header_names(ignore_headers, name="ignore_headers")

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        r"""Async equivalent of
        :meth:`CacheTransport.handle_request`."""
        if not is_cacheable_request(request, cacheable_methods=self._cacheable_methods):
            return await self._transport.handle_async_request(request)
        key = build_cache_key(request, ignore_headers=self._ignore_headers)
        if (entry := await self._cache.aget(key)) is not None:
            logger.debug(
                "Serving %s %s from cache", request.method, redact_url_credentials(request.url)
            )
            return entry_to_response(entry)
        response = await self._transport.handle_async_request(request)
        if not is_cacheable_response(response):
            return response
        entry = response_to_entry(response, await aread_raw_body(response))
        if not self._cache.read_only:
            await self._cache.aset(key, entry)
        return entry_to_response(entry, extensions=response.extensions)

    async def aclose(self) -> None:
        r"""Close the wrapped transport."""
        await self._transport.aclose()
