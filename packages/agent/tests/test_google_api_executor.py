"""Shared Google API executor: runs off the event loop and retries only transient failures."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

import httplib2
import pytest
from googleapiclient.errors import HttpError
from tenacity import wait_none

from common.tools.providers.gcalendar.utils import execute_gcalendar_request
from common.tools.providers.gdrive.utils import execute_gdrive_request
from common.tools.providers.gmail.utils import execute_gmail_request
from common.tools.utils import google_api
from common.tools.utils.google_api import (
    MAX_ATTEMPTS,
    GoogleApiTransientError,
    execute_google_request,
    is_rate_limited,
)


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(google_api, "_retry_wait", wait_none())


def _http_error(status: int, body: dict[str, Any] | None = None) -> HttpError:
    content = json.dumps(body or {"error": {"code": status, "message": "boom"}})
    return HttpError(httplib2.Response({"status": status}), content.encode())


def _rate_limit_body(reason: str, key: str = "errors") -> dict[str, Any]:
    return {"error": {"code": 403, "message": "slow down", key: [{"reason": reason}]}}


class _FakeRequest:
    """Stands in for googleapiclient's HttpRequest: each execute() takes the next outcome."""

    def __init__(self, *outcomes: Any) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0

    def execute(self) -> Any:
        self.calls += 1
        outcome = self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


async def _run(request: _FakeRequest) -> Any:
    return await execute_google_request(
        request, api_name="Gmail", semaphore=asyncio.Semaphore(5)
    )


async def test_execute_runs_in_a_worker_thread_so_the_event_loop_keeps_running() -> None:
    released = threading.Event()

    class _BlockingRequest:
        def execute(self) -> dict[str, str]:
            # Only a coroutine on the event loop sets the event. If execute() ran on
            # the loop thread, that coroutine could not run and this would time out.
            if not released.wait(timeout=2):
                raise AssertionError("event loop was blocked while execute() ran")
            return {"id": "m1"}

    async def release() -> None:
        released.set()

    releaser = asyncio.create_task(release())
    result = await execute_google_request(
        _BlockingRequest(), api_name="Gmail", semaphore=asyncio.Semaphore(1)
    )
    await releaser

    assert result == {"id": "m1"}


@pytest.mark.parametrize(
    ("status", "body", "exc_type", "message"),
    [
        (400, None, Exception, "Gmail API error: 400"),
        (404, None, Exception, "Gmail API error: 404"),
        (401, None, ValueError, "Gmail credentials expired"),
        (403, None, ValueError, "Gmail credentials expired"),
        (403, _rate_limit_body("insufficientPermissions"), ValueError, "Gmail credentials expired"),
    ],
)
async def test_permanent_http_errors_are_raised_without_retrying(
    status: int, body: dict | None, exc_type: type[Exception], message: str
) -> None:
    request = _FakeRequest(_http_error(status, body))

    with pytest.raises(exc_type, match=message) as excinfo:
        await _run(request)

    assert request.calls == 1
    assert not isinstance(excinfo.value, GoogleApiTransientError)


@pytest.mark.parametrize(
    "error",
    [
        _http_error(429),
        _http_error(500),
        _http_error(503),
        _http_error(403, _rate_limit_body("userRateLimitExceeded")),
        _http_error(403, _rate_limit_body("RATE_LIMIT_EXCEEDED", key="details")),
        TimeoutError("read timed out"),
        ConnectionResetError("connection reset by peer"),
        httplib2.ServerNotFoundError("Unable to find the server at gmail.googleapis.com"),
    ],
)
async def test_transient_errors_are_retried_until_the_request_succeeds(error: Exception) -> None:
    request = _FakeRequest(error, {"messages": []})

    assert await _run(request) == {"messages": []}
    assert request.calls == 2


async def test_transient_errors_give_up_after_max_attempts_with_the_last_error() -> None:
    request = _FakeRequest(_http_error(503))

    with pytest.raises(GoogleApiTransientError, match="Gmail API server/quota error: 503"):
        await _run(request)

    assert request.calls == MAX_ATTEMPTS


async def test_unexpected_non_network_errors_are_not_retried() -> None:
    request = _FakeRequest(KeyError("payload"))

    with pytest.raises(Exception, match="An unexpected error occurred with Gmail API: KeyError") as excinfo:
        await _run(request)

    assert request.calls == 1
    assert not isinstance(excinfo.value, GoogleApiTransientError)
    assert isinstance(excinfo.value.__cause__, KeyError)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (json.dumps(_rate_limit_body("rateLimitExceeded")).encode(), True),
        (json.dumps(_rate_limit_body("RATE_LIMIT_EXCEEDED", key="details")).encode(), True),
        (json.dumps(_rate_limit_body("forbidden")).encode(), False),
        (json.dumps({"error": {"code": 403, "errors": "not-a-list"}}).encode(), False),
        (json.dumps(["unexpected", "shape"]).encode(), False),
        (b"<html>Forbidden</html>", False),
        (b"\xff\xfe", False),
    ],
)
def test_is_rate_limited(content: bytes, expected: bool) -> None:
    error = HttpError(httplib2.Response({"status": 403}), content)

    assert is_rate_limited(error) is expected


@pytest.mark.parametrize(
    ("execute", "api_name"),
    [
        (execute_gmail_request, "Gmail"),
        (execute_gcalendar_request, "Google Calendar"),
        (execute_gdrive_request, "Google Drive"),
    ],
)
async def test_provider_helpers_use_the_shared_executor(execute: Any, api_name: str) -> None:
    not_found = _FakeRequest(_http_error(404))
    with pytest.raises(Exception, match=f"{api_name} API error: 404"):
        await execute(not_found)
    assert not_found.calls == 1

    flaky = _FakeRequest(_http_error(502), {"items": [1]})
    assert await execute(flaky) == {"items": [1]}
    assert flaky.calls == 2
