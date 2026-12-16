"""Shared REST executor (Slack, Notion, Outlook): timeouts and retrying only transient failures."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

import pytest
import requests

from common.tools.providers.notion.utils import execute_notion_request
from common.tools.providers.outlook.utils import execute_outlook_request
from common.tools.providers.slack.utils import execute_slack_request
from common.tools.utils import rest_api
from common.tools.utils.rest_api import (
    DEFAULT_TIMEOUT,
    MAX_ATTEMPTS,
    RestApiError,
    RestApiTransientError,
    execute_rest_request,
)

URL = "https://api.example.com/v1/things"


def _response(status: int, body: Any = None, *, raw: bytes | None = None) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.url = URL
    response.reason = "Reason"
    response._content = raw if raw is not None else json.dumps(body if body is not None else {}).encode()
    return response


class _FakeRequests:
    """Stands in for ``requests.request``: each call takes the next outcome and records its arguments."""

    def __init__(self, *outcomes: Any) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []
        self.thread_ids: list[int] = []

    def __call__(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        self.calls.append({"method": method, "url": url, **kwargs})
        self.thread_ids.append(threading.get_ident())
        outcome = self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rest_api, "_retry_wait", lambda retry_state: 0)


def _install(monkeypatch: pytest.MonkeyPatch, *outcomes: Any) -> _FakeRequests:
    fake = _FakeRequests(*outcomes)
    monkeypatch.setattr(rest_api.requests, "request", fake)
    return fake


async def _run(**kwargs: Any) -> Any:
    return await execute_rest_request(
        "GET", URL, api_name="Notion", semaphore=asyncio.Semaphore(5), **kwargs
    )


async def test_returns_parsed_json_from_a_worker_thread_with_a_default_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _install(monkeypatch, _response(200, {"ok": True}))

    result = await _run(headers={"X-Test": "1"}, params={"limit": 5})

    assert result == {"ok": True}
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["timeout"] == DEFAULT_TIMEOUT
    assert call["headers"] == {"X-Test": "1"}
    assert call["params"] == {"limit": 5}
    assert fake.thread_ids[0] != threading.get_ident()


async def test_caller_timeout_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, _response(200, {}))

    await _run(timeout=5)

    assert fake.calls[0]["timeout"] == 5


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_permanent_http_errors_are_raised_without_retrying(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    fake = _install(monkeypatch, _response(status, {"message": "nope"}))

    with pytest.raises(RestApiError) as excinfo:
        await _run()

    assert not isinstance(excinfo.value, RestApiTransientError)
    assert str(excinfo.value).startswith(f"Notion API error: {status}")
    assert len(fake.calls) == 1


@pytest.mark.parametrize("status", sorted(rest_api.RETRYABLE_STATUSES))
async def test_transient_http_errors_are_retried(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    fake = _install(monkeypatch, _response(status), _response(200, {"ok": True}))

    assert await _run() == {"ok": True}
    assert len(fake.calls) == 2


async def test_persistent_transient_error_gives_up_after_max_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _install(monkeypatch, _response(503))

    with pytest.raises(RestApiTransientError, match="Notion API error: 503"):
        await _run()

    assert len(fake.calls) == MAX_ATTEMPTS


@pytest.mark.parametrize(
    "error",
    [requests.ConnectionError("connection reset"), requests.ReadTimeout("read timed out")],
)
async def test_network_errors_are_retried(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    fake = _install(monkeypatch, error, _response(200, {"ok": True}))

    assert await _run() == {"ok": True}
    assert len(fake.calls) == 2


async def test_invalid_json_body_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, _response(200, raw=b"<html>oops</html>"))

    with pytest.raises(RestApiError, match="not valid JSON"):
        await _run()

    assert len(fake.calls) == 1


async def test_semaphore_is_released_while_waiting_to_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    semaphore = asyncio.Semaphore(1)
    locked_during_wait: list[bool] = []

    def wait(retry_state: Any) -> float:
        locked_during_wait.append(semaphore.locked())
        return 0

    monkeypatch.setattr(rest_api, "_retry_wait", wait)
    _install(monkeypatch, _response(429), _response(200, {}))

    await execute_rest_request("GET", URL, api_name="Slack", semaphore=semaphore)

    assert locked_during_wait == [False]


async def test_slack_network_failure_raises_a_slack_error_and_keeps_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A ConnectionError carries ``response=None``; the old code read
    # ``e.response.status_code`` on the last attempt and crashed with AttributeError.
    fake = _install(monkeypatch, requests.ConnectionError("connection refused"))

    with pytest.raises(RestApiError, match="Slack API error: connection refused"):
        await execute_slack_request(
            "POST", URL, "xoxb-token", json={"text": "hi"}, headers={"X-Trace": "abc"}
        )

    assert len(fake.calls) == MAX_ATTEMPTS
    for call in fake.calls:
        assert call["headers"] == {
            "X-Trace": "abc",
            "Authorization": "Bearer xoxb-token",
            "Content-Type": "application/json",
        }
        assert call["json"] == {"text": "hi"}
        assert call["timeout"] == DEFAULT_TIMEOUT


async def test_notion_request_sends_version_header(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, _response(200, {"results": []}))

    result = await execute_notion_request("POST", URL, "secret", json={"page_size": 10})

    assert result == {"results": []}
    assert fake.calls[0]["headers"]["Notion-Version"] == "2022-06-28"
    assert fake.calls[0]["headers"]["Authorization"] == "Bearer secret"


async def test_outlook_not_found_is_raised_once(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, _response(404, {"error": {"code": "ErrorItemNotFound"}}))

    with pytest.raises(RestApiError, match="Outlook API error: 404"):
        await execute_outlook_request("GET", URL, "token")

    assert len(fake.calls) == 1
