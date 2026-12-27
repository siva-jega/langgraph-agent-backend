"""HTTP status codes for the non-streaming ``POST /agents/chat`` endpoint."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.modules.agents import route as agents_route

SESSION_ID = "6f1c1f4e-8d2a-4d7e-9a7b-1f2e3d4c5b6a"

BODY = {
    "message": "Where is my order?",
    "chatId": "chat-1",
    "agentId": "agent-1",
    "sessionId": SESSION_ID,
    "customerEmail": "ada@example.com",
}


class _FakeRepo:
    def __init__(self, config: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self._config = config
        self._error = error

    async def get_config(self, agent_id: str) -> dict[str, Any] | None:
        if self._error is not None:
            raise self._error
        return self._config


async def _post_chat(
    monkeypatch: pytest.MonkeyPatch, repo: _FakeRepo
) -> tuple[int, Any, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    async def fake_non_streaming(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"success": True, "data": {"message": "On its way"}}

    monkeypatch.setattr(agents_route, "_repo", repo)
    monkeypatch.setattr(agents_route, "process_chat_request_non_streaming", fake_non_streaming)

    app = FastAPI()
    app.include_router(agents_route.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post("/agents/chat", json=BODY)
    return response.status_code, response.json(), calls


async def test_unknown_agent_returns_404_not_500(monkeypatch: pytest.MonkeyPatch) -> None:
    status, body, calls = await _post_chat(monkeypatch, _FakeRepo(config=None))
    assert status == 404
    assert body == {"detail": "Agent agent-1 not found"}
    assert calls == []


async def test_known_agent_runs_chat_with_merged_params(monkeypatch: pytest.MonkeyPatch) -> None:
    config = {"agent_id": "agent-1", "user_id": "owner-1", "config": {"persona": {}}}
    status, body, calls = await _post_chat(monkeypatch, _FakeRepo(config=config))
    assert status == 200
    assert body == {"success": True, "data": {"message": "On its way"}}
    assert len(calls) == 1
    params = calls[0]["additional_params"]
    assert params["user_id"] == "owner-1"
    assert params["config"] == {"persona": {}}
    assert params["chat_id"] == "chat-1"
    assert params["session_id"] == SESSION_ID
    assert params["customer_email"] == "ada@example.com"
    assert calls[0]["agent_id"] == "agent-1"


async def test_unexpected_error_still_returns_500(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _FakeRepo(error=RuntimeError("database unavailable"))
    status, body, calls = await _post_chat(monkeypatch, repo)
    assert status == 500
    assert body == {"detail": "Internal server error"}
    assert calls == []
