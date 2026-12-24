r"""Unit tests of ``persista.http.requests``."""

from __future__ import annotations

import logging
from unittest.mock import Mock, call, patch

import pytest

from persista.http.requests import _get_with_retries, fetch_response
from persista.http.retry import RetryPolicy
from persista.testing.fixtures import requests_available
from persista.utils.imports import is_requests_available

if is_requests_available():
    import requests

MODULE = "persista.http.requests"
URL = "https://example.com"


def response_of(status: int = 200, headers: dict[str, str] | None = None) -> Mock:
    return Mock(status_code=status, content=b"", headers=headers or {})


def session_of(*outcomes: object) -> Mock:
    return Mock(get=Mock(side_effect=outcomes))


@pytest.fixture
def sleep() -> object:
    with patch(f"{MODULE}.time.sleep") as mock:
        yield mock


####################################
#     Tests for fetch_response     #
####################################


@requests_available
def test_fetch_response_success() -> None:
    response = response_of()
    assert fetch_response(URL, session=session_of(response)) is response


@requests_available
def test_fetch_response_passes_url_headers_and_timeout() -> None:
    session = session_of(response_of())
    fetch_response(URL, timeout=10, headers={"X-Custom": "value"}, session=session)
    session.get.assert_called_once_with(URL, headers={"X-Custom": "value"}, timeout=10)


@requests_available
def test_fetch_response_provided_session_is_not_closed() -> None:
    session = session_of(response_of())
    fetch_response(URL, session=session)
    session.close.assert_not_called()


@requests_available
def test_fetch_response_own_session_is_closed() -> None:
    with (
        patch("requests.Session.get", return_value=response_of()),
        patch("requests.Session.close") as close,
    ):
        fetch_response(URL)
    close.assert_called_once_with()


@requests_available
def test_fetch_response_own_session_is_closed_on_error() -> None:
    error = requests.exceptions.ConnectionError("boom")
    with (
        patch("requests.Session.get", side_effect=error),
        patch("requests.Session.close") as close,
        pytest.raises(requests.exceptions.ConnectionError, match=r"boom"),
    ):
        fetch_response(URL, max_retries=0)
    close.assert_called_once_with()


@pytest.mark.usefixtures("sleep")
@requests_available
def test_fetch_response_retries_with_a_provided_session() -> None:
    session = session_of(response_of(503), response_of())
    assert fetch_response(URL, session=session).status_code == 200


@pytest.mark.usefixtures("sleep")
@requests_available
def test_fetch_response_custom_retry_status_codes() -> None:
    session = session_of(response_of(418), response_of())
    fetch_response(URL, retry_status_codes=[418], session=session)
    assert session.get.call_count == 2


@pytest.mark.parametrize(
    ("kwargs", "error", "message"),
    [
        pytest.param({"max_retries": -1}, ValueError, r"max_retries must be", id="retries"),
        pytest.param({"max_delay": -1}, ValueError, r"max_delay must be", id="delay"),
        pytest.param(
            {"retry_status_codes": [99]},
            ValueError,
            r"must be one of range\(100, 600\)",
            id="status",
        ),
    ],
)
@requests_available
def test_fetch_response_invalid_argument(
    kwargs: dict, error: type[Exception], message: str
) -> None:
    session = session_of()
    with pytest.raises(error, match=message):
        fetch_response(URL, session=session, **kwargs)
    session.get.assert_not_called()


@requests_available
def test_fetch_response_raises_http_error_on_4xx() -> None:
    response = Mock(status_code=404, content=b"")
    response.raise_for_status.side_effect = requests.exceptions.HTTPError("404")
    session = Mock(get=Mock(return_value=response))

    with pytest.raises(requests.exceptions.HTTPError, match=r"404"):
        fetch_response("https://example.com", session=session)


def test_fetch_response_raises_when_requests_not_available() -> None:
    error_message = "'requests' package is required but not installed."

    def _raise() -> None:
        raise RuntimeError(error_message)

    with (
        patch(f"{MODULE}.check_requests", _raise),
        pytest.raises(RuntimeError, match=r"'requests' package is required but not installed."),
    ):
        fetch_response("https://example.com")


@requests_available
def test_fetch_response_does_not_log_the_password(caplog: pytest.LogCaptureFixture) -> None:
    session = Mock()
    session.get.return_value = Mock(status_code=200, content=b"")
    with caplog.at_level(logging.DEBUG, logger="persista"):
        fetch_response("https://user:s3cret@example.com/items", session=session)
    messages = [record.getMessage() for record in caplog.records]
    assert messages[0] == "Fetching https://example.com/items..."


#######################################
#     Tests for _get_with_retries     #
#######################################


def get(session: Mock, **kwargs: object) -> object:
    return _get_with_retries(session, URL, policy=RetryPolicy(**kwargs), headers=None, timeout=5)


@requests_available
def test__get_with_retries_backoff(sleep: Mock) -> None:
    get(session_of(*[response_of(503)] * 4), max_retries=3)
    assert sleep.call_args_list == [call(1.0), call(2.0), call(4.0)]


@requests_available
def test__get_with_retries_retry_after(sleep: Mock) -> None:
    get(session_of(response_of(503, {"Retry-After": "7"}), response_of()))
    sleep.assert_called_once_with(7.0)


@requests_available
def test__get_with_retries_max_delay(sleep: Mock) -> None:
    get(session_of(response_of(503, {"Retry-After": "700"}), response_of()), max_delay=2)
    sleep.assert_called_once_with(2.0)


@pytest.mark.usefixtures("sleep")
@requests_available
def test__get_with_retries_returns_the_last_response() -> None:
    last = response_of(503)
    assert get(session_of(response_of(503), last), max_retries=1) is last


@requests_available
def test__get_with_retries_status_not_retried(sleep: Mock) -> None:
    get(session_of(response_of(404)))
    sleep.assert_not_called()


@pytest.mark.parametrize("name", ["ConnectionError", "ReadTimeout", "ChunkedEncodingError"])
@pytest.mark.usefixtures("sleep")
@requests_available
def test__get_with_retries_transient_error(name: str) -> None:
    error = getattr(requests.exceptions, name)("boom")
    assert get(session_of(error, response_of())).status_code == 200


@pytest.mark.usefixtures("sleep")
@requests_available
def test__get_with_retries_raises_the_last_error() -> None:
    session = session_of(*[requests.exceptions.ConnectionError("boom")] * 3)
    with pytest.raises(requests.exceptions.ConnectionError, match=r"boom"):
        get(session, max_retries=2)
    assert session.get.call_count == 3


@requests_available
def test__get_with_retries_other_error(sleep: Mock) -> None:
    session = session_of(requests.exceptions.InvalidURL("bad"))
    with pytest.raises(requests.exceptions.InvalidURL, match=r"bad"):
        get(session)
    sleep.assert_not_called()
