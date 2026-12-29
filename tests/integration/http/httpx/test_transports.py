r"""Tests of the ``httpx`` transports against a local server and a
remote one, without patching."""

from __future__ import annotations

import gzip
import socket
import time
from typing import TYPE_CHECKING, Any

import pytest

from persista.cache import Cache
from persista.http.retry import RetryPolicy
from persista.store import SQLiteStore
from persista.testing.fixtures import httpx_available
from persista.utils.imports import is_httpx_available
from tests.integration.http.server_helpers import DROP, STALL, Answer, run_server

if is_httpx_available():
    import httpx

    from persista.http.httpx import (
        AsyncCacheTransport,
        AsyncRetryTransport,
        CacheTransport,
        RetryTransport,
    )

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator
    from pathlib import Path

REMOTE_URL = "https://jsonplaceholder.typicode.com/todos/1"

# The delays of the retries are short.
FAST = RetryPolicy(max_delay=0.01)

UNAVAILABLE = Answer(503, {"retry-after": "0"})
COMPRESSED = Answer(200, {"content-encoding": "gzip"}, body=gzip.compress(b"hello"))
REDIRECT = Answer(301, {"location": "/final"})
FINAL = Answer(200, [("x-a", "1"), ("x-a", "2")])


@pytest.fixture
def cache() -> Iterator[Cache]:
    with Cache() as cache:
        yield cache


def make_client(cache: Cache | None = None, *, policy: RetryPolicy = FAST, **kwargs: Any) -> Any:
    r"""Return a client that retries, and caches if a cache is given."""
    # The proxy variables of the environment are not used with a transport.
    transport = RetryTransport(httpx.HTTPTransport(), policy=policy)
    if cache is not None:
        transport = CacheTransport(transport, cache=cache)
    return httpx.Client(transport=transport, timeout=10, **kwargs)


def make_async_client(
    cache: Cache | None = None, *, policy: RetryPolicy = FAST, **kwargs: Any
) -> Any:
    r"""Async equivalent of ``make_client``."""
    transport = AsyncRetryTransport(httpx.AsyncHTTPTransport(), policy=policy)
    if cache is not None:
        transport = AsyncCacheTransport(transport, cache=cache)
    return httpx.AsyncClient(transport=transport, timeout=10, **kwargs)


def describe(response: Any) -> tuple:
    r"""Return what a response from the cache must keep."""
    return (
        str(response.url),
        response.status_code,
        response.headers.get_list("x-a"),
        response.content,
        [(str(r.url), r.status_code) for r in response.history],
    )


def unused_port() -> int:
    r"""Return a port of the local host on which nothing listens."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


###########################
#     Remote server       #
###########################


@httpx_available
def test_get_of_remote_server(cache: Cache) -> None:
    r"""Test that a response of a remote server is served again from the
    cache."""
    with make_client(cache) as client:
        first = client.get(REMOTE_URL)
        second = client.get(REMOTE_URL)
    assert (second.status_code, second.json()) == (200, first.json())


@httpx_available
async def test_get_of_remote_server_async(cache: Cache) -> None:
    r"""Test the same with the async transports."""

    async with make_async_client(cache) as client:
        first = await client.get(REMOTE_URL)
        second = await client.get(REMOTE_URL)
    assert (second.status_code, second.json()) == (200, first.json())


###################
#     Cache       #
###################


@httpx_available
def test_cached_redirect_and_repeated_headers(cache: Cache) -> None:
    r"""Test that a hit has the URL, the history and the repeated
    headers of the response of the server."""
    with run_server(REDIRECT, FINAL) as server, make_client(cache, follow_redirects=True) as client:
        first = describe(client.get(f"{server.url}/start"))
        second = describe(client.get(f"{server.url}/start"))
    assert (second, server.paths) == (first, ["/start", "/final"])
    assert first == (
        f"{server.url}/final",
        200,
        ["1", "2"],
        b"ok",
        [(f"{server.url}/start", 301)],
    )


@httpx_available
async def test_cached_redirect_and_repeated_headers_async(cache: Cache) -> None:
    r"""Test the same with the async transports."""
    with run_server(REDIRECT, FINAL) as server:
        async with make_async_client(cache, follow_redirects=True) as client:
            first = describe(await client.get(f"{server.url}/start"))
            second = describe(await client.get(f"{server.url}/start"))
    assert (second, server.paths) == (first, ["/start", "/final"])


@httpx_available
def test_temporary_redirect_is_sent_again(cache: Cache) -> None:
    r"""Test that a 302 is not cached, but its target is."""
    redirect = Answer(302, {"location": "/final"})
    with (
        run_server(redirect, FINAL, redirect) as server,
        make_client(cache, follow_redirects=True) as client,
    ):
        client.get(f"{server.url}/start")
        client.get(f"{server.url}/start")
    assert server.paths == ["/start", "/final", "/start"]


@httpx_available
def test_cached_compressed_body(cache: Cache) -> None:
    r"""Test that a compressed body is decoded on a hit as on a miss."""
    with run_server(COMPRESSED) as server, make_client(cache) as client:
        bodies = [client.get(server.url).content for _ in range(2)]
    assert (bodies, len(server.paths)) == ([b"hello", b"hello"], 1)


@httpx_available
def test_cached_stream_in_a_json_store(tmp_path: Path) -> None:
    r"""Test that ``stream`` reads the raw body from a cache that keeps
    JSON, on a miss and on a hit."""
    with (
        Cache(SQLiteStore(tmp_path / "cache.sqlite")) as cache,
        run_server(COMPRESSED) as server,
        make_client(cache) as client,
    ):
        bodies = []
        for _ in range(2):
            with client.stream("GET", server.url) as response:
                bodies.append(b"".join(response.iter_raw()))
    assert (bodies, len(server.paths)) == ([COMPRESSED.body] * 2, 1)


@httpx_available
async def test_cached_stream_async(cache: Cache) -> None:
    r"""Test the same with the async transports."""
    with run_server(COMPRESSED) as server:
        async with make_async_client(cache) as client:
            bodies = []
            for _ in range(2):
                async with client.stream("GET", server.url) as response:
                    bodies.append(b"".join([chunk async for chunk in response.aiter_raw()]))
    assert (bodies, len(server.paths)) == ([COMPRESSED.body] * 2, 1)


@httpx_available
def test_auth_of_the_client_is_cached_per_user(cache: Cache) -> None:
    r"""Test that an authenticated response is cached, and not served to
    another user."""
    with (
        run_server(Answer()) as server,
        make_client(cache, auth=("alice", "a")) as alice,
        make_client(cache, auth=("bob", "b")) as bob,
    ):
        for client in (alice, alice, bob):
            client.get(server.url)
    assert len(server.paths) == 2


@httpx_available
def test_response_with_set_cookie_is_not_cached(cache: Cache) -> None:
    r"""Test that a response that sets a cookie is asked again."""
    with run_server(Answer(200, {"set-cookie": "a=1"})) as server, make_client(cache) as client:
        client.get(server.url)
        client.cookies.clear()
        client.get(server.url)
    assert len(server.paths) == 2


@httpx_available
def test_one_shot_body_is_not_cached(cache: Cache) -> None:
    r"""Test that a request whose body is an iterator is not cached."""
    with run_server(Answer()) as server, make_client(cache) as client:
        for _ in range(2):
            client.request("GET", server.url, content=iter([b"a"]))
    assert server.bodies == [b"a", b"a"]


#####################
#     Retries       #
#####################


@httpx_available
def test_retries_unavailable_server() -> None:
    r"""Test that a 503 is retried with the same body."""
    with run_server(UNAVAILABLE, Answer()) as server, make_client() as client:
        response = client.put(server.url, json={"a": 1})
    assert (response.status_code, server.bodies) == (200, [b'{"a":1}', b'{"a":1}'])


@httpx_available
def test_retry_after_above_max_delay_is_not_retried() -> None:
    r"""Test that the response is returned if the server asks to wait
    longer than ``max_delay``."""
    answers = (Answer(503, {"retry-after": "3600"}), Answer())
    with run_server(*answers) as server, make_client() as client:
        start = time.monotonic()
        response = client.get(server.url)
    assert (response.status_code, server.methods) == (503, ["GET"])
    assert time.monotonic() - start < 5


@httpx_available
async def test_retry_after_above_max_delay_is_not_retried_async() -> None:
    r"""Test the same with the async transport."""
    with run_server(Answer(503, {"retry-after": "3600"}), Answer()) as server:
        async with make_async_client() as client:
            response = await client.get(server.url)
    assert (response.status_code, server.methods) == (503, ["GET"])


@httpx_available
def test_does_not_retry_post() -> None:
    r"""Test that a ``POST`` is sent once."""
    with run_server(UNAVAILABLE) as server, make_client() as client:
        response = client.post(server.url, content=b"a")
    assert (response.status_code, server.methods) == (503, ["POST"])


@httpx_available
def test_does_not_resend_one_shot_body() -> None:
    r"""Test that an iterator body is sent once."""
    with run_server(UNAVAILABLE, Answer()) as server, make_client() as client:
        response = client.put(server.url, content=iter([b"a", b"b"]))
    assert (response.status_code, server.bodies) == (503, [b"ab"])


@httpx_available
async def test_does_not_resend_one_shot_body_async() -> None:
    r"""Test that an async iterator body is sent once."""

    async def body() -> AsyncIterator[bytes]:
        yield b"a"
        yield b"b"

    with run_server(UNAVAILABLE, Answer()) as server:
        async with make_async_client() as client:
            response = await client.put(server.url, content=body())
    assert (response.status_code, server.bodies) == (503, [b"ab"])


@httpx_available
def test_retries_after_timeout() -> None:
    r"""Test that a request that timed out is retried."""
    with run_server(STALL, Answer()) as server, make_client() as client:
        response = client.get(server.url, timeout=0.2)
    assert (response.status_code, server.methods) == (200, ["GET", "GET"])


@httpx_available
def test_retries_dropped_connection() -> None:
    r"""Test that a dropped connection is retried."""
    with run_server(DROP, Answer()) as server, make_client() as client:
        response = client.get(server.url)
    assert (response.status_code, server.methods) == (200, ["GET", "GET"])


@httpx_available
async def test_retries_dropped_connection_async() -> None:
    r"""Test the same with the async transport."""
    with run_server(DROP, Answer()) as server:
        async with make_async_client() as client:
            response = await client.get(server.url)
    assert (response.status_code, server.methods) == (200, ["GET", "GET"])


@httpx_available
def test_raises_after_the_last_refused_connection() -> None:
    r"""Test that the error of the last attempt is raised."""
    policy = RetryPolicy(max_retries=2, max_delay=0)
    with (
        make_client(policy=policy) as client,
        pytest.raises(httpx.ConnectError, match=r"refused"),
    ):
        client.get(f"http://127.0.0.1:{unused_port()}")


@httpx_available
def test_digest_auth_with_retry() -> None:
    r"""Test that the digest authentication of ``httpx`` works through
    the retries."""
    challenge = Answer(401, {"www-authenticate": 'Digest realm="r", nonce="n", qop="auth"'})
    answers = (challenge, UNAVAILABLE, Answer())
    with (
        run_server(*answers) as server,
        make_client(auth=httpx.DigestAuth("a", "b")) as client,
    ):
        response = client.get(server.url)
    assert response.status_code == 200
    assert server.requests[-1][1]["authorization"].startswith("Digest ")


@httpx_available
def test_cache_transport_ignored_headers_send_one_request(cache: Cache) -> None:
    r"""Test that requests that differ by an ignored header only reach a
    real server once."""
    with run_server(Answer(body=b"ok")) as server:
        transport = CacheTransport(
            httpx.HTTPTransport(), cache=cache, ignore_headers=("x-request-id",)
        )
        with httpx.Client(transport=transport, timeout=10) as client:
            for request_id in ("1", "2", "3"):
                client.get(server.url, headers={"X-Request-ID": request_id})
        assert [headers["x-request-id"] for _, headers, _ in server.requests] == ["1"]


@httpx_available
async def test_async_cache_transport_ignored_headers_send_one_request(cache: Cache) -> None:
    r"""Test that async requests that differ by an ignored header only
    reach a real server once."""
    with run_server(Answer(body=b"ok")) as server:
        transport = AsyncCacheTransport(
            httpx.AsyncHTTPTransport(), cache=cache, ignore_headers=("x-request-id",)
        )
        async with httpx.AsyncClient(transport=transport, timeout=10) as client:
            for request_id in ("1", "2"):
                await client.get(server.url, headers={"X-Request-ID": request_id})
        assert len(server.requests) == 1
