"""Gmail channel replies: the blocking Gmail client must run off the event loop.

The channel SQS consumer runs inside the agent service, so a Gmail send made on
the event loop froze every web chat stream in the process until Google answered.
"""

from __future__ import annotations

import asyncio
import base64
import email
import threading
from typing import Any, Callable

import pytest

from app.modules.channels.providers.gmail.adapter import GmailAdapter
from app.modules.channels.schemas import (
    InboundMessagePayload,
    InboundSender,
    NormalizedInboundMessage,
)


def _inbound() -> NormalizedInboundMessage:
    return NormalizedInboundMessage(
        id="inbound-1",
        timestamp="2026-12-28T10:00:00Z",
        channel="gmail",
        agentId="agent-1",
        integrationId="int-1",
        workspaceId="ws-1",
        chatId="chat-1",
        sender=InboundSender(displayName="Asha", email="asha@example.com"),
        message=InboundMessagePayload(
            text="Where is my order?",
            subject="Order status",
            messageId="mid-1",
            threadId="thread-1",
            originalMessageId="<orig-1@mail.gmail.com>",
        ),
    )


class _FakeSendRequest:
    def __init__(self, on_execute: Callable[[], Any]) -> None:
        self._on_execute = on_execute

    def execute(self) -> Any:
        return self._on_execute()


class _FakeGmailService:
    """Mimics ``service.users().messages().send(...).execute()``."""

    def __init__(self, on_execute: Callable[[], Any]) -> None:
        self._on_execute = on_execute
        self.sent: list[dict[str, Any]] = []

    def users(self) -> "_FakeGmailService":
        return self

    def messages(self) -> "_FakeGmailService":
        return self

    def send(self, userId: str, body: dict[str, Any]) -> _FakeSendRequest:
        self.sent.append({"userId": userId, "body": body})
        return _FakeSendRequest(self._on_execute)


def _use_service(
    monkeypatch: pytest.MonkeyPatch,
    service: _FakeGmailService,
    seen: dict[str, Any] | None = None,
) -> None:
    def fake_build(integration: dict) -> _FakeGmailService:
        if seen is not None:
            seen["build_thread"] = threading.get_ident()
        return service

    monkeypatch.setattr(GmailAdapter, "_build_gmail_service", staticmethod(fake_build))


async def test_send_keeps_the_event_loop_free_while_gmail_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_thread = threading.get_ident()
    loop_ran = threading.Event()
    seen: dict[str, Any] = {}

    def on_execute() -> dict[str, Any]:
        seen["execute_thread"] = threading.get_ident()
        # The flag is set by a coroutine on the event loop, so it can only be
        # set while Gmail is "answering" if the loop is not blocked by this call.
        seen["loop_ran_meanwhile"] = loop_ran.wait(timeout=2)
        return {"id": "sent-1"}

    service = _FakeGmailService(on_execute)
    _use_service(monkeypatch, service, seen)

    async def other_request() -> None:
        loop_ran.set()

    result, _ = await asyncio.gather(
        GmailAdapter().send("<p>Hi</p>", "Hi", _inbound(), {"creds": {}}),
        other_request(),
    )

    assert result.success is True
    assert result.messageId == "sent-1"
    assert seen["loop_ran_meanwhile"] is True
    assert seen["execute_thread"] != loop_thread
    assert seen["build_thread"] != loop_thread


async def test_send_replies_in_the_same_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    service = _FakeGmailService(lambda: {"id": "sent-2"})
    _use_service(monkeypatch, service)

    result = await GmailAdapter().send(
        "<p>It shipped.</p>", "It shipped.", _inbound(), {"creds": {}}
    )

    assert result.success is True
    assert len(service.sent) == 1
    call = service.sent[0]
    assert call["userId"] == "me"
    assert call["body"]["threadId"] == "thread-1"

    mime = email.message_from_bytes(base64.urlsafe_b64decode(call["body"]["raw"]))
    assert mime["To"] == "asha@example.com"
    assert mime["Subject"] == "Re: Order status"
    assert mime["In-Reply-To"] == "<orig-1@mail.gmail.com>"
    assert mime["References"] == "<orig-1@mail.gmail.com>"
    bodies = {part.get_content_type(): part.get_payload(decode=True) for part in mime.walk()}
    assert bodies["text/plain"] == b"It shipped."
    assert bodies["text/html"] == b"<p>It shipped.</p>"


async def test_send_reports_missing_credentials_as_a_failed_send() -> None:
    result = await GmailAdapter().send("<p>Hi</p>", "Hi", _inbound(), {"creds": {}})

    assert result.success is False
    assert "Missing encrypted Gmail credentials" in (result.error or "")


async def test_send_reports_gmail_errors_without_resending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def on_execute() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise TimeoutError("timed out")

    _use_service(monkeypatch, _FakeGmailService(on_execute))

    result = await GmailAdapter().send("<p>Hi</p>", "Hi", _inbound(), {"creds": {}})

    assert result.success is False
    assert result.error == "timed out"
    # messages.send is not idempotent: a retry could email the shopper twice.
    assert calls == 1
