"""Domain allowlist matching for the customer-facing agent stream endpoint."""

from __future__ import annotations

from typing import Any, AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.modules.agents import route as agents_route
from app.modules.agents.route import _check_domain_allowed, _normalize_allowed_domain

SESSION_ID = "6f1c1f4e-8d2a-4d7e-9a7b-1f2e3d4c5b6a"


@pytest.mark.parametrize(
    "entry",
    [
        "shop.example.com",
        "https://shop.example.com",
        "https://shop.example.com/",
        "http://shop.example.com:8443/store",
        "Shop.Example.com",
        "shop.example.com/",
        "shop.example.com/store",
        "shop.example.com:8443",
        "  shop.example.com  ",
        "HTTPS://SHOP.EXAMPLE.COM",
    ],
)
def test_allowlist_entry_forms_match_request_hostname(entry: str) -> None:
    assert _normalize_allowed_domain(entry) == "shop.example.com"
    assert _check_domain_allowed("shop.example.com", [entry]) is True


@pytest.mark.parametrize(
    ("request_domain", "allowed"),
    [
        ("evil.com", ["shop.example.com"]),
        ("shop.example.com.evil.com", ["shop.example.com"]),
        ("shop.example.com", ["example.com"]),
        ("example.com", ["shop.example.com/"]),
        ("shop.example.com", ["   "]),
    ],
)
def test_other_hosts_are_still_rejected(request_domain: str, allowed: list[str]) -> None:
    assert _check_domain_allowed(request_domain, allowed) is False


def test_empty_allowlist_allows_any_domain() -> None:
    assert _check_domain_allowed("anything.example", []) is True


def test_localhost_is_always_allowed() -> None:
    assert _check_domain_allowed("localhost", ["shop.example.com"]) is True


def test_missing_request_domain_is_rejected_when_allowlist_is_set() -> None:
    assert _check_domain_allowed("", ["shop.example.com"]) is False


@pytest.mark.parametrize("malformed", ["https://[::1", "[::1"])
def test_malformed_entry_does_not_raise(malformed: str) -> None:
    assert _normalize_allowed_domain(malformed) == malformed
    assert _check_domain_allowed("shop.example.com", [malformed, "shop.example.com"]) is True


def test_non_string_entries_are_ignored() -> None:
    assert _check_domain_allowed("shop.example.com", [None, 42, "Shop.Example.com/"]) is True


class _FakeRepo:
    def __init__(self, domains: list[str]) -> None:
        self._domains = domains

    async def get_config(self, agent_id: str) -> dict[str, Any]:
        return {"agent_id": agent_id, "domains": self._domains, "config": {}}


async def _post_stream(
    monkeypatch: pytest.MonkeyPatch, domains: list[str], origin: str
) -> tuple[int, str]:
    async def fake_process_chat_request(**kwargs: Any) -> AsyncIterator[str]:
        yield 'data: {"type":"chat_message","text":"ok"}\n\n'

    monkeypatch.setattr(agents_route, "process_chat_request", fake_process_chat_request)

    app = FastAPI()
    app.state.agents_repo = _FakeRepo(domains)
    app.include_router(agents_route.router)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post(
            "/agents/stream",
            json={
                "message": "Where is my order?",
                "chatId": "chat-1",
                "agentId": "agent-1",
                "sessionId": SESSION_ID,
                "isPreview": False,
            },
            headers={"Origin": origin},
        )
    return response.status_code, response.text


@pytest.mark.asyncio
async def test_stream_accepts_origin_listed_without_scheme_and_with_trailing_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status, body = await _post_stream(monkeypatch, ["Shop.Example.com/"], "https://shop.example.com")

    assert status == 200
    assert '"text":"ok"' in body


@pytest.mark.asyncio
async def test_stream_rejects_origin_not_in_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    status, _ = await _post_stream(monkeypatch, ["shop.example.com"], "https://evil.example.net")

    assert status == 401
