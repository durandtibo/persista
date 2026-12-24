r"""Provide HTTP helper functions for fetching remote content."""

from __future__ import annotations

__all__ = ["fetch_response"]


import contextlib
import logging
import time
from typing import TYPE_CHECKING

from persista.http.retry import DEFAULT_MAX_DELAY, DEFAULT_RETRY_STATUS_CODES, RetryPolicy
from persista.utils.imports import check_requests, is_requests_available
from persista.utils.url import redact_url_credentials

if TYPE_CHECKING or is_requests_available():
    import requests
else:  # pragma: no cover
    from persista.utils.fallback.requests import requests

if TYPE_CHECKING:
    from collections.abc import Iterable

logger: logging.Logger = logging.getLogger(__name__)


def fetch_response(
    url: str,
    *,
    timeout: float = 30,
    max_retries: int = 3,
    retry_status_codes: Iterable[int] | None = None,
    max_delay: float = DEFAULT_MAX_DELAY,
    headers: dict[str, str] | None = None,
    session: requests.Session | None = None,
) -> requests.Response:
    """Fetch a URL with a ``GET`` request, with automatic retries and
    timeout.

    The retries follow :class:`~persista.http.retry.RetryPolicy`, as
    those of the ``httpx`` clients: after a connection error, a timeout, a
    truncated response or a response whose status is in
    ``retry_status_codes``. The delay is the one of the ``Retry-After``
    header of the response, or ``2 ** (n - 1)`` seconds before the retry
    ``n``, and is at most ``max_delay``.

    If a ``session`` is provided it is used directly, allowing callers to
    share a single session across multiple calls for connection pooling.
    Otherwise a new session is created and closed automatically. The
    retries of this function add to those of an adapter of a provided
    session.

    The messages of the errors of ``requests`` are not rewritten: they can
    contain the URL, including the credentials that it has.

    Args:
        url: The full URL to fetch.
        timeout: Request timeout in seconds per attempt. Defaults to 30.
        max_retries: Maximum number of retry attempts on transient failures.
            Defaults to 3. Set to 0 to disable retries.
        retry_status_codes: HTTP status codes that should trigger a retry.
            Pass ``None`` to use the default set (429, 500, 502, 503, 504).
        max_delay: The maximum delay between two attempts, in seconds.
            Defaults to 60.
        headers: HTTP headers to include in the request. Pass ``None`` to
            send no custom headers (the default). Pass an empty dict to
            send no headers explicitly.
        session: An optional :class:`requests.Session` to reuse. When
            ``None``, a new session is created and closed after the request
            completes.

    Returns:
        The :class:`requests.Response` object for the completed request.

    Raises:
        RuntimeError: if the ``requests`` package is not installed.
        TypeError: If a retry argument has a wrong type.
        ValueError: If a retry argument has an invalid value.
        requests.exceptions.ConnectTimeout: If the connection of all the
            attempts exceeds ``timeout`` seconds.
        requests.exceptions.HTTPError: On 4xx/5xx responses that are not
            retried (e.g. 404, 403).
        requests.exceptions.ReadTimeout: If the server of the last attempt
            does not answer within ``timeout`` seconds.
        requests.exceptions.ConnectionError: If the host is unreachable
            after all retries are exhausted.
        requests.exceptions.RequestException: For any other unrecoverable
            network failure.

    Example:
        ```pycon
        >>> from persista.http.requests import fetch_response
        >>> html = fetch_response(  # doctest: +SKIP
        ...     "https://jsonplaceholder.typicode.com/todos/1",
        ...     timeout=10,
        ...     max_retries=5,
        ... )

        ```
    """
    check_requests()
    policy = RetryPolicy(
        max_retries=max_retries,
        retry_status_codes=(
            DEFAULT_RETRY_STATUS_CODES if retry_status_codes is None else retry_status_codes
        ),
        max_delay=max_delay,
    )
    logger.debug("Fetching %s...", redact_url_credentials(url))
    with requests.Session() if session is None else contextlib.nullcontext(session) as active:
        response = _get_with_retries(active, url, policy=policy, headers=headers, timeout=timeout)
    response.raise_for_status()
    return response


def _get_with_retries(
    session: requests.Session,
    url: str,
    *,
    policy: RetryPolicy,
    headers: dict[str, str] | None,
    timeout: float,
) -> requests.Response:
    """Send a ``GET`` request until it succeeds or cannot be retried.

    Args:
        session: The session that sends the request.
        url: The URL of the request.
        policy: The retry policy.
        headers: The headers of the request, or ``None``.
        timeout: The timeout of each attempt, in seconds.

    Returns:
        The response of the last attempt, whatever its status.

    Raises:
        requests.exceptions.RequestException: If the last attempt did not
            get a response.
    """
    attempt = 0
    while True:
        attempt += 1
        retry_after = None
        start = time.perf_counter()
        try:
            response = session.get(url, headers=headers, timeout=timeout)
        # The other errors, such as an invalid URL, fail again.
        except (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
            requests.exceptions.ChunkedEncodingError,
        ) as error:
            if attempt > policy.max_retries:
                raise
            # The message of the error is not logged: it can contain the URL.
            reason = type(error).__name__
        else:
            logger.debug(
                "Response received: HTTP %d (%d bytes) in %.2fs",
                response.status_code,
                len(response.content),
                time.perf_counter() - start,
            )
            if response.status_code not in policy.retry_status_codes:
                return response
            if attempt > policy.max_retries:
                return response
            retry_after = response.headers.get("Retry-After")
            reason = f"HTTP {response.status_code}"
        delay = policy.get_delay(attempt, retry_after=retry_after)
        logger.debug(
            "Retrying in %.2fs (attempt %d/%d, %s)", delay, attempt, policy.max_retries, reason
        )
        time.sleep(delay)
