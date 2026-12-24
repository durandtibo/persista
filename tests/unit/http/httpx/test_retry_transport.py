from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from persista.http import httpx as transports
from persista.http.retry import RetryPolicy
from persista.testing.fixtures import httpx_available, httpx_not_available
from persista.utils.imports import is_httpx_available

if TYPE_CHECKING or is_httpx_available():
    import httpx

    from persista.http.httpx.retry_transport import (
        AsyncRetryTransport,
        RetryTransport,
        plan_retry,
    )

if TYPE_CHECKING:
    from collections.abc import Iterator

URL = "https://example.com"

# No delay between the attempts.
FAST = {"max_delay": 0}


class Script:
    r"""Answer the requests with a list of status codes or errors."""

    def __init__(self, *answers: Any) -> None:
        self.answers = answers
        self.requests: list = []
        self.responses: list = []

    def __call__(self, request: Any) -> Any:
        answer = self.answers[min(len(self.requests), len(self.answers) - 1)]
        self.requests.append(request)
        if isinstance(answer, Exception):
            raise answer
        response = httpx.Response(answer)
        self.responses.append(response)
        return response


def make_client(script: Script, **kwargs: Any) -> Any:
    transport = RetryTransport(httpx.MockTransport(script), policy=RetryPolicy(**kwargs))
    return httpx.Client(transport=transport)


@pytest.fixture(autouse=True)
def _no_sleep() -> Iterator[None]:
    with patch("persista.http.httpx.retry_transport.time.sleep"):
        yield


################################
#     Tests for plan_retry     #
################################


@httpx_available
def test_plan_retry_status() -> None:
    request = httpx.Request("GET", URL)
    response = httpx.Response(503, headers={"retry-after": "3"})
    assert plan_retry(request, response, policy=RetryPolicy(), attempt=1) == 3.0


@httpx_available
@pytest.mark.parametrize("status", [200, 404])
def test_plan_retry_status_not_retried(status: int) -> None:
    request = httpx.Request("GET", URL)
    assert plan_retry(request, httpx.Response(status), policy=RetryPolicy(), attempt=1) is None


@httpx_available
def test_plan_retry_retry_after_too_long() -> None:
    request = httpx.Request("GET", URL)
    response = httpx.Response(503, headers={"retry-after": "3600"})
    assert plan_retry(request, response, policy=RetryPolicy(), attempt=1) is None


@httpx_available
def test_plan_retry_no_attempt_left() -> None:
    request = httpx.Request("GET", URL)
    policy = RetryPolicy(max_retries=1)
    assert plan_retry(request, httpx.Response(503), policy=policy, attempt=2) is None


@httpx_available
def test_plan_retry_method_not_retried() -> None:
    request = httpx.Request("POST", URL)
    assert plan_retry(request, httpx.Response(503), policy=RetryPolicy(), attempt=1) is None


@httpx_available
def test_plan_retry_one_shot_body() -> None:
    request = httpx.Request("PUT", URL, content=iter([b"a"]))
    assert plan_retry(request, httpx.Response(503), policy=RetryPolicy(), attempt=1) is None


@httpx_available
def test_plan_retry_transient_error() -> None:
    request = httpx.Request("GET", URL)
    error = httpx.ConnectError("refused")
    assert plan_retry(request, error, policy=RetryPolicy(**FAST), attempt=1) == 0.0


@httpx_available
@pytest.mark.parametrize("name", ["UnsupportedProtocol", "LocalProtocolError"])
def test_plan_retry_permanent_error(name: str) -> None:
    request = httpx.Request("GET", URL)
    error = getattr(httpx, name)("bad")
    assert plan_retry(request, error, policy=RetryPolicy(), attempt=1) is None


@httpx_available
def test_plan_retry_log_hides_credentials(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="persista.http.httpx.retry_transport")
    request = httpx.Request("GET", "https://user:secret@example.com")
    plan_retry(request, httpx.Response(503), policy=RetryPolicy(**FAST), attempt=1)
    assert "secret" not in caplog.text


####################################
#     Tests for RetryTransport     #
####################################


@httpx_available
def test_retry_transport_retries_status() -> None:
    script = Script(503, 200)
    with make_client(script) as client:
        assert client.get(URL).status_code == 200


@httpx_available
def test_retry_transport_closes_retried_response() -> None:
    script = Script(503, 200)
    with make_client(script) as client:
        client.get(URL)
    assert script.responses[0].is_closed


@httpx_available
def test_retry_transport_returns_last_response() -> None:
    script = Script(503)
    with make_client(script, max_retries=2) as client:
        status = client.get(URL).status_code
    assert (status, len(script.requests)) == (503, 3)


@httpx_available
def test_retry_transport_retries_error() -> None:
    script = Script(httpx.ConnectError("refused"), 200)
    with make_client(script, **FAST) as client:
        assert client.get(URL).status_code == 200


@httpx_available
def test_retry_transport_raises_last_error() -> None:
    script = Script(httpx.ConnectError("refused"))
    with (
        make_client(script, max_retries=1) as client,
        pytest.raises(httpx.ConnectError, match=r"refused"),
    ):
        client.get(URL)
    assert len(script.requests) == 2


@httpx_available
def test_retry_transport_does_not_retry_permanent_error() -> None:
    script = Script(httpx.UnsupportedProtocol("bad scheme"))
    with make_client(script) as client, pytest.raises(httpx.UnsupportedProtocol, match=r"bad"):
        client.get(URL)
    assert len(script.requests) == 1


@httpx_available
def test_retry_transport_extension_replaces_policy() -> None:
    script = Script(503, 200)
    with make_client(script) as client:
        response = client.get(URL, extensions={"persista_retry": RetryPolicy(max_retries=0)})
    assert response.status_code == 503


@httpx_available
def test_retry_transport_default_policy() -> None:
    assert RetryTransport(httpx.MockTransport(Script(200)))._policy.max_retries == 3


@httpx_available
def test_retry_transport_close() -> None:
    inner = httpx.MockTransport(Script(200))
    with patch.object(inner, "close") as close:
        RetryTransport(inner).close()
    close.assert_called_once_with()


#########################################
#     Tests for AsyncRetryTransport     #
#########################################


def make_async_client(script: Script, **kwargs: Any) -> Any:
    transport = AsyncRetryTransport(
        httpx.MockTransport(script), policy=RetryPolicy(**{**FAST, **kwargs})
    )
    return httpx.AsyncClient(transport=transport)


@httpx_available
@pytest.mark.parametrize("first", [503, "error"])
async def test_async_retry_transport_retries(first: object) -> None:
    script = Script(httpx.ConnectError("refused") if first == "error" else first, 200)
    async with make_async_client(script) as client:
        response = await client.get(URL)
    assert response.status_code == 200


@httpx_available
async def test_async_retry_transport_raises_last_error() -> None:
    script = Script(httpx.ConnectError("refused"))
    async with make_async_client(script, max_retries=1) as client:
        with pytest.raises(httpx.ConnectError, match=r"refused"):
            await client.get(URL)
    assert len(script.requests) == 2


@httpx_available
async def test_async_retry_transport_returns_last_response() -> None:
    script = Script(503)
    async with make_async_client(script, max_retries=1) as client:
        response = await client.get(URL)
    assert response.status_code == 503


@httpx_available
async def test_async_retry_transport_aclose() -> None:
    inner = httpx.MockTransport(Script(200))
    with patch.object(inner, "aclose") as aclose:
        await AsyncRetryTransport(inner).aclose()
    aclose.assert_awaited_once_with()


@httpx_not_available
@pytest.mark.parametrize("name", ["RetryTransport", "AsyncRetryTransport"])
def test_retry_transport_without_httpx(name: str) -> None:
    with pytest.raises(RuntimeError, match=r"'httpx' package is required but not installed"):
        getattr(transports, name)(object())
