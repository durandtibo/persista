from __future__ import annotations

import base64
import gzip
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from persista.cache import Cache
from persista.http import httpx as transports
from persista.store import InMemoryStore
from persista.testing.fixtures import httpx_available, httpx_not_available
from persista.utils.imports import is_httpx_available

if TYPE_CHECKING or is_httpx_available():
    import httpx

    from persista.http.httpx.cache_transport import (
        AsyncCacheTransport,
        CacheTransport,
        aread_raw_body,
        build_cache_key,
        entry_to_response,
        is_cacheable_request,
        is_cacheable_response,
        normalize_header_names,
        read_raw_body,
        response_to_entry,
    )

if TYPE_CHECKING:
    from collections.abc import Generator

URL = "https://example.com"
GET = frozenset({"GET"})


class Handler:
    r"""Answer each request with a response whose body is the number of
    the request."""

    def __init__(self, status: int = 200, **kwargs: Any) -> None:
        self.status = status
        self.kwargs = kwargs
        self.count = 0

    def __call__(self, request: Any) -> Any:
        del request
        self.count += 1
        return httpx.Response(self.status, content=str(self.count).encode(), **self.kwargs)


@pytest.fixture
def cache() -> Generator[Cache]:
    with Cache() as cache:
        yield cache


def make_client(handler: Handler, cache: Cache, **kwargs: Any) -> Any:
    transport = CacheTransport(httpx.MockTransport(handler), cache=cache, **kwargs)
    return httpx.Client(transport=transport)


def make_async_client(handler: Handler, cache: Cache) -> Any:
    transport = AsyncCacheTransport(httpx.MockTransport(handler), cache=cache)
    return httpx.AsyncClient(transport=transport)


##########################################
#     Tests for is_cacheable_request     #
##########################################


@httpx_available
def test_is_cacheable_request() -> None:
    assert is_cacheable_request(httpx.Request("GET", URL), cacheable_methods=GET)


@httpx_available
@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"method": "POST"}, id="method"),
        pytest.param({"method": "GET", "content": iter([b"a"])}, id="one-shot-body"),
        pytest.param({"method": "GET", "extensions": {"persista_cache": False}}, id="extension"),
    ],
)
def test_is_cacheable_request_false(kwargs: dict[str, Any]) -> None:
    assert not is_cacheable_request(httpx.Request(url=URL, **kwargs), cacheable_methods=GET)


###########################################
#     Tests for is_cacheable_response     #
###########################################


@httpx_available
@pytest.mark.parametrize("status", [200, 201, 204, 301, 308])
def test_is_cacheable_response(status: int) -> None:
    assert is_cacheable_response(httpx.Response(status))


@httpx_available
@pytest.mark.parametrize("status", [101, 302, 303, 307, 404, 500])
def test_is_cacheable_response_status_not_cached(status: int) -> None:
    assert not is_cacheable_response(httpx.Response(status))


@httpx_available
def test_is_cacheable_response_set_cookie() -> None:
    assert not is_cacheable_response(httpx.Response(200, headers={"Set-Cookie": "a=1"}))


#########################################################
#     Tests for read_raw_body and aread_raw_body        #
#########################################################


class AsyncOnlyStream(httpx.AsyncByteStream if is_httpx_available() else object):
    r"""A stream that can only be read asynchronously."""

    async def __aiter__(self) -> Any:
        yield b"a"
        yield b"b"


@httpx_available
def test_read_raw_body_does_not_decode() -> None:
    body = gzip.compress(b"hello")
    response = httpx.Response(
        200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(body)
    )
    assert read_raw_body(response) == body


@httpx_available
def test_read_raw_body_closes_the_response() -> None:
    response = httpx.Response(200, stream=httpx.ByteStream(b"a"))
    read_raw_body(response)
    assert response.is_closed


@httpx_available
def test_read_raw_body_async_stream() -> None:
    with pytest.raises(TypeError, match=r"must return a response with a sync stream"):
        read_raw_body(httpx.Response(200, stream=AsyncOnlyStream()))


@httpx_available
async def test_aread_raw_body() -> None:
    assert await aread_raw_body(httpx.Response(200, stream=AsyncOnlyStream())) == b"ab"


@httpx_available
async def test_aread_raw_body_sync_stream() -> None:
    response = httpx.Response(200)
    response.stream = httpx.SyncByteStream()
    with pytest.raises(TypeError, match=r"must return a response with an async stream"):
        await aread_raw_body(response)


#####################################
#     Tests for build_cache_key     #
#####################################


@httpx_available
def test_build_cache_key_is_deterministic() -> None:
    assert build_cache_key(httpx.Request("GET", URL)) == build_cache_key(httpx.Request("GET", URL))


@httpx_available
@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"method": "HEAD", "url": URL}, id="method"),
        pytest.param({"method": "GET", "url": f"{URL}/a"}, id="url"),
        pytest.param({"method": "GET", "url": URL, "headers": {"a": "1"}}, id="headers"),
        pytest.param({"method": "GET", "url": URL, "content": b"a"}, id="body"),
    ],
)
def test_build_cache_key_differs(kwargs: dict[str, Any]) -> None:
    assert build_cache_key(httpx.Request(**kwargs)) != build_cache_key(httpx.Request("GET", URL))


#############################################################
#     Tests for response_to_entry and entry_to_response     #
#############################################################


@httpx_available
def test_response_to_entry() -> None:
    response = httpx.Response(201, headers=[("x-a", "1"), ("x-a", "2")])
    assert response_to_entry(response, b"ok") == {
        "status_code": 201,
        "headers": [["x-a", "1"], ["x-a", "2"]],
        "content": "b2s=",
    }


@httpx_available
def test_entry_to_response_keeps_repeated_and_binary_headers() -> None:
    headers = [(b"x-a", b"1"), (b"x-a", b"\xe9")]
    entry = response_to_entry(httpx.Response(200, headers=headers), b"")
    assert entry_to_response(entry).headers.raw == headers


@httpx_available
def test_entry_to_response_decodes_compressed_body() -> None:
    entry = {
        "status_code": 200,
        "headers": [["content-encoding", "gzip"]],
        "content": base64.b64encode(gzip.compress(b"hello")).decode(),
    }
    assert entry_to_response(entry).read() == b"hello"


@httpx_available
def test_entry_to_response_extensions() -> None:
    entry = {"status_code": 200, "headers": [], "content": ""}
    response = entry_to_response(entry, extensions={"http_version": b"HTTP/2"})
    assert response.http_version == "HTTP/2"


####################################
#     Tests for CacheTransport     #
####################################


@httpx_available
def test_cache_transport_hit(cache: Cache) -> None:
    with make_client(Handler(), cache) as client:
        assert [client.get(URL).text, client.get(URL).text] == ["1", "1"]


@httpx_available
def test_cache_transport_json_store() -> None:
    with Cache(InMemoryStore()) as cache, make_client(Handler(), cache) as client:
        assert [client.get(URL).text, client.get(URL).text] == ["1", "1"]


@httpx_available
def test_cache_transport_hit_streams(cache: Cache) -> None:
    with make_client(Handler(), cache) as client:
        client.get(URL)
        with client.stream("GET", URL) as response:
            assert b"".join(response.iter_raw()) == b"1"


@httpx_available
@pytest.mark.parametrize("method", ["POST", "HEAD"])
def test_cache_transport_method_not_cacheable(method: str, cache: Cache) -> None:
    handler = Handler()
    with make_client(handler, cache) as client:
        client.request(method, URL)
        client.request(method, URL)
    assert handler.count == 2


@httpx_available
def test_cache_transport_cacheable_methods(cache: Cache) -> None:
    handler = Handler()
    with make_client(handler, cache, cacheable_methods=["post"]) as client:
        client.post(URL)
        client.post(URL)
    assert handler.count == 1


@httpx_available
def test_cache_transport_extension_skips_cache(cache: Cache) -> None:
    handler = Handler()
    with make_client(handler, cache) as client:
        client.get(URL)
        response = client.get(URL, extensions={"persista_cache": False})
    assert response.text == "2"


@httpx_available
@pytest.mark.parametrize("status", [302, 404])
def test_cache_transport_status_not_cached(status: int, cache: Cache) -> None:
    handler = Handler(status)
    with make_client(handler, cache) as client:
        client.get(URL)
        client.get(URL)
    assert handler.count == 2


@httpx_available
def test_cache_transport_auth_is_part_of_the_key(cache: Cache) -> None:
    with make_client(Handler(), cache) as client:
        client.get(URL, auth=("alice", "a"))
        response = client.get(URL, auth=("bob", "b"))
    assert response.text == "2"


@httpx_available
def test_cache_transport_read_only_cache_reads_and_does_not_write() -> None:
    handler = Handler()
    with Cache(InMemoryStore(read_only=True)) as cache, make_client(handler, cache) as client:
        assert [client.get(URL).text, client.get(URL).text] == ["1", "2"]


@httpx_available
def test_cache_transport_closed_cache() -> None:
    with (
        make_client(Handler(), Cache()) as client,
        pytest.raises(RuntimeError, match=r"is not open"),
    ):
        client.get(URL)


@httpx_available
def test_cache_transport_log_hides_credentials(
    cache: Cache, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="persista.http.httpx.cache_transport")
    with make_client(Handler(), cache) as client:
        client.get("https://user:secret@example.com")
        client.get("https://user:secret@example.com")
    assert "secret" not in "".join(
        record.getMessage()
        for record in caplog.records
        if record.name == "persista.http.httpx.cache_transport"
    )


@httpx_available
def test_cache_transport_cacheable_methods_str(cache: Cache) -> None:
    with pytest.raises(TypeError, match=r"cacheable_methods must be a collection of str"):
        CacheTransport(httpx.MockTransport(Handler()), cache=cache, cacheable_methods="GET")


@httpx_available
def test_cache_transport_close(cache: Cache) -> None:
    inner = httpx.MockTransport(Handler())
    with patch.object(inner, "close") as close:
        CacheTransport(inner, cache=cache).close()
    close.assert_called_once_with()


#########################################
#     Tests for AsyncCacheTransport     #
#########################################


@httpx_available
async def test_async_cache_transport_hit(cache: Cache) -> None:
    async with make_async_client(Handler(), cache) as client:
        assert [(await client.get(URL)).text, (await client.get(URL)).text] == ["1", "1"]


@httpx_available
@pytest.mark.parametrize(("method", "status"), [("POST", 200), ("GET", 404)])
async def test_async_cache_transport_not_cached(method: str, status: int, cache: Cache) -> None:
    handler = Handler(status)
    async with make_async_client(handler, cache) as client:
        await client.request(method, URL)
        await client.request(method, URL)
    assert handler.count == 2


@httpx_available
async def test_async_cache_transport_read_only_cache() -> None:
    async with (
        Cache(InMemoryStore(read_only=True)) as cache,
        make_async_client(Handler(), cache) as client,
    ):
        await client.get(URL)
        response = await client.get(URL)
    assert response.text == "2"


@httpx_available
async def test_async_cache_transport_aclose(cache: Cache) -> None:
    inner = httpx.MockTransport(Handler())
    with patch.object(inner, "aclose") as aclose:
        await AsyncCacheTransport(inner, cache=cache).aclose()
    aclose.assert_awaited_once_with()


@httpx_not_available
@pytest.mark.parametrize("name", ["CacheTransport", "AsyncCacheTransport"])
def test_cache_transport_without_httpx(name: str) -> None:
    with pytest.raises(RuntimeError, match=r"'httpx' package is required but not installed"):
        getattr(transports, name)(object(), cache=Cache())


############################################
#     Tests for normalize_header_names     #
############################################


def test_normalize_header_names() -> None:
    names = ["X-Request-ID", "traceparent", "x-request-id"]
    assert normalize_header_names(names, name="ignore_headers") == {"x-request-id", "traceparent"}


def test_normalize_header_names_empty() -> None:
    assert normalize_header_names((), name="ignore_headers") == frozenset()


@pytest.mark.parametrize("names", ["x-a", 1, [1]])
def test_normalize_header_names_wrong_type_raises(names: Any) -> None:
    with pytest.raises(TypeError, match=r"ignore_headers must be a collection of str"):
        normalize_header_names(names, name="ignore_headers")


####################################
#     Tests for ignore_headers     #
####################################


@httpx_available
@pytest.mark.parametrize("ignored", ["x-id", "X-ID"])
def test_build_cache_key_ignored_header(ignored: str) -> None:
    first = httpx.Request("GET", URL, headers={"X-Id": "1"})
    second = httpx.Request("GET", URL, headers={"x-id": "2"})
    assert build_cache_key(first, ignore_headers=[ignored]) == build_cache_key(
        second, ignore_headers=[ignored]
    )


@httpx_available
def test_build_cache_key_ignored_header_absent() -> None:
    with_header = httpx.Request("GET", URL, headers={"x-id": "1"})
    assert build_cache_key(with_header, ignore_headers=("x-id",)) == build_cache_key(
        httpx.Request("GET", URL), ignore_headers=("x-id",)
    )


@httpx_available
def test_build_cache_key_other_header_differs() -> None:
    first = httpx.Request("GET", URL, headers={"x-a": "1"})
    second = httpx.Request("GET", URL, headers={"x-a": "2"})
    assert build_cache_key(first, ignore_headers=("x-id",)) != build_cache_key(
        second, ignore_headers=("x-id",)
    )


@httpx_available
def test_build_cache_key_ignore_headers_str_raises() -> None:
    with pytest.raises(TypeError, match=r"ignore_headers must be a collection of str"):
        build_cache_key(httpx.Request("GET", URL), ignore_headers="x-id")


@httpx_available
@pytest.mark.parametrize("transport", ["CacheTransport", "AsyncCacheTransport"])
def test_cache_transport_ignore_headers_str_raises(transport: str, cache: Cache) -> None:
    cls = {"CacheTransport": CacheTransport, "AsyncCacheTransport": AsyncCacheTransport}[transport]
    with pytest.raises(TypeError, match=r"ignore_headers must be a collection of str"):
        cls(httpx.MockTransport(Handler()), cache=cache, ignore_headers="x-id")


@httpx_available
def test_cache_transport_ignore_headers_hit(cache: Cache) -> None:
    handler = Handler()
    with make_client(handler, cache, ignore_headers=iter(["X-Id"])) as client:
        client.get(URL, headers={"x-id": "1"})
        client.get(URL, headers={"x-id": "2"})
        client.get(URL, headers={"x-id": "3"})
    assert handler.count == 1


@httpx_available
def test_cache_transport_ignored_header_is_sent(cache: Cache) -> None:
    sent = []

    def handler(request: Any) -> Any:
        sent.append(request.headers["x-id"])
        return httpx.Response(200)

    transport = CacheTransport(httpx.MockTransport(handler), cache=cache, ignore_headers=["x-id"])
    with httpx.Client(transport=transport) as client:
        client.get(URL, headers={"x-id": "1"})
    assert sent == ["1"]


@httpx_available
async def test_async_cache_transport_ignore_headers_hit(cache: Cache) -> None:
    handler = Handler()
    transport = AsyncCacheTransport(
        httpx.MockTransport(handler), cache=cache, ignore_headers=["x-id"]
    )
    async with httpx.AsyncClient(transport=transport) as client:
        await client.get(URL, headers={"x-id": "1"})
        await client.get(URL, headers={"x-id": "2"})
    assert handler.count == 1
