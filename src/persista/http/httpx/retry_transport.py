r"""Provide ``httpx`` transports that send a failed request again."""

from __future__ import annotations

__all__ = ["RETRY_EXTENSION", "AsyncRetryTransport", "RetryTransport", "plan_retry"]

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from persista.http.retry import RetryPolicy
from persista.utils.imports import check_httpx, is_httpx_available
from persista.utils.url import redact_url_credentials

if TYPE_CHECKING or is_httpx_available():
    import httpx
else:  # pragma: no cover
    from persista.utils.fallback.httpx import httpx

logger: logging.Logger = logging.getLogger(__name__)

RETRY_EXTENSION: str = "persista_retry"
"""The name of the request extension that replaces the retry policy of a
transport for one request."""


def plan_retry(
    request: httpx.Request,
    outcome: httpx.Response | httpx.TransportError,
    *,
    policy: RetryPolicy,
    attempt: int,
) -> float | None:
    r"""Decide if a request is sent again after an attempt.

    A request is sent again if its method is retried, if its body can be
    sent several times (not a one-shot stream), and after a response whose
    status is retried or a transport error that another attempt can avoid
    (not an unsupported URL scheme, nor a request that breaks the
    protocol).

    Args:
        request: The request that was sent.
        outcome: The response of the attempt, or the transport error that
            it raised.
        policy: The retry policy of the request.
        attempt: The number of attempts made, starting at 1.

    Returns:
        The delay to wait before the next attempt, in seconds, or
        ``None`` if the request is not sent again, also when the response
        asks to wait more than ``max_delay``.

    Example:
        ```pycon
        >>> import httpx
        >>> from persista.http.httpx.retry_transport import plan_retry
        >>> from persista.http.retry import RetryPolicy
        >>> request = httpx.Request("GET", "https://example.com")
        >>> plan_retry(
        ...     request,
        ...     httpx.Response(503, headers={"retry-after": "2"}),
        ...     policy=RetryPolicy(),
        ...     attempt=1,
        ... )
        2.0
        >>> plan_retry(request, httpx.Response(200), policy=RetryPolicy(), attempt=1) is None
        True

        ```
    """
    max_retries = policy.get_max_retries(request.method)
    # A one-shot stream cannot be sent again.
    if attempt > max_retries or not isinstance(request.stream, httpx.ByteStream):
        return None
    retry_after = None
    if isinstance(outcome, httpx.Response):
        if outcome.status_code not in policy.retry_status_codes:
            return None
        retry_after = outcome.headers.get("retry-after")
        reason = f"HTTP {outcome.status_code}"
    elif isinstance(outcome, (httpx.UnsupportedProtocol, httpx.LocalProtocolError)):
        return None
    else:
        # The message of the error is not logged: it can contain the URL.
        reason = type(outcome).__name__
    delay = policy.get_delay(attempt, retry_after=retry_after)
    if delay is not None:
        logger.debug(
            "Retrying %s %s in %.2fs (attempt %d/%d, %s)",
            request.method,
            redact_url_credentials(request.url),
            delay,
            attempt,
            max_retries,
            reason,
        )
    return delay


class RetryTransport(httpx.BaseTransport):
    r"""A transport that sends a failed request again.

    It wraps another transport, such as an ``httpx.HTTPTransport``, and
    is given to an ``httpx.Client``, which keeps its whole interface::

        httpx.Client(transport=RetryTransport(httpx.HTTPTransport()))

    A request is sent again after a response whose status is in
    ``retry_status_codes`` of the policy, or after a transport error
    (``httpx.TransportError``, except ``UnsupportedProtocol`` and
    ``LocalProtocolError``). Only the methods in ``retry_methods`` are
    retried, by default the idempotent ones, and only a request whose
    body is not a one-shot stream (an iterator, a file or a ``files``
    upload). See :class:`~persista.http.retry.RetryPolicy` for the delay.
    After the last attempt, its response is returned or its error raised.
    An error raised while the body of a response is read is not retried.

    A transport receives one request per redirect, so each one has its
    own retries. ``extensions={"persista_retry": policy}`` replaces the
    policy for one request.

    Args:
        transport: The transport that sends the requests. Closing this
            transport closes it.
        policy: The retry policy. Defaults to ``RetryPolicy()``.

    Raises:
        RuntimeError: If the ``httpx`` package is not installed.

    Example:
        ```pycon
        >>> import httpx
        >>> from persista.http.httpx import RetryTransport
        >>> from persista.http.retry import RetryPolicy
        >>> answers = iter([httpx.Response(503), httpx.Response(200, text="ok")])
        >>> transport = RetryTransport(
        ...     httpx.MockTransport(lambda request: next(answers)),
        ...     policy=RetryPolicy(max_delay=0),
        ... )
        >>> with httpx.Client(transport=transport) as client:
        ...     client.get("https://example.com").text
        ...
        'ok'

        ```
    """

    def __init__(
        self, transport: httpx.BaseTransport, *, policy: RetryPolicy | None = None
    ) -> None:
        check_httpx()
        self._transport = transport
        self._policy = RetryPolicy() if policy is None else policy

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        r"""Send a request until it succeeds or cannot be retried.

        Args:
            request: The request.

        Returns:
            The response of the last attempt.

        Raises:
            httpx.TransportError: If the last attempt did not get a
                response.
        """
        policy = request.extensions.get(RETRY_EXTENSION, self._policy)
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self._transport.handle_request(request)
            except httpx.TransportError as error:
                delay = plan_retry(request, error, policy=policy, attempt=attempt)
                if delay is None:
                    raise
            else:
                delay = plan_retry(request, response, policy=policy, attempt=attempt)
                if delay is None:
                    return response
                response.close()
            time.sleep(delay)

    def close(self) -> None:
        r"""Close the wrapped transport."""
        self._transport.close()


class AsyncRetryTransport(httpx.AsyncBaseTransport):
    r"""Async equivalent of :class:`RetryTransport`, for an
    ``httpx.AsyncClient``.

    Args:
        transport: The transport that sends the requests, such as an
            ``httpx.AsyncHTTPTransport``. Closing this transport closes
            it.
        policy: The retry policy. Defaults to ``RetryPolicy()``.

    Raises:
        RuntimeError: If the ``httpx`` package is not installed.

    Example:
        ```pycon
        >>> import asyncio
        >>> import httpx
        >>> from persista.http.httpx import AsyncRetryTransport
        >>> async def main():
        ...     transport = AsyncRetryTransport(
        ...         httpx.MockTransport(lambda request: httpx.Response(200, text="ok"))
        ...     )
        ...     async with httpx.AsyncClient(transport=transport) as client:
        ...         return (await client.get("https://example.com")).text
        ...
        >>> asyncio.run(main())
        'ok'

        ```
    """

    def __init__(
        self, transport: httpx.AsyncBaseTransport, *, policy: RetryPolicy | None = None
    ) -> None:
        check_httpx()
        self._transport = transport
        self._policy = RetryPolicy() if policy is None else policy

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        r"""Async equivalent of
        :meth:`RetryTransport.handle_request`."""
        policy = request.extensions.get(RETRY_EXTENSION, self._policy)
        attempt = 0
        while True:
            attempt += 1
            try:
                response = await self._transport.handle_async_request(request)
            except httpx.TransportError as error:
                delay = plan_retry(request, error, policy=policy, attempt=attempt)
                if delay is None:
                    raise
            else:
                delay = plan_retry(request, response, policy=policy, attempt=attempt)
                if delay is None:
                    return response
                await response.aclose()
            await asyncio.sleep(delay)

    async def aclose(self) -> None:
        r"""Close the wrapped transport."""
        await self._transport.aclose()
