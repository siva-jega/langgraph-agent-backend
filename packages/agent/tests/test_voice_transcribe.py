"""Status codes and results of ``POST /voice/transcribe``.

The Sarvam API is replaced by an ``httpx.MockTransport``; no network is used.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.modules.voice import router as voice_router
from app.modules.voice.service import voice_service

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
async def post_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Callable[..., Any]]:
    """Return ``call(handler, api_key=...)`` -> (status, json, sarvam requests)."""
    clients: list[httpx.AsyncClient] = []

    async def call(handler: Handler, api_key: str | None = "test-key") -> tuple[int, Any, list]:
        seen: list[httpx.Request] = []

        def recording(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)

        sarvam = httpx.AsyncClient(transport=httpx.MockTransport(recording))
        clients.append(sarvam)
        monkeypatch.setattr(voice_service, "client", sarvam)
        monkeypatch.setattr(voice_service, "api_key", api_key)

        app = FastAPI()
        app.include_router(voice_router)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/voice/transcribe",
                files={"audio": ("clip.webm", b"fake-audio-bytes", "audio/webm")},
            )
        return response.status_code, response.json(), seen

    yield call
    for sarvam in clients:
        await sarvam.aclose()


async def test_transcript_is_returned(post_audio: Callable[..., Any]) -> None:
    status, body, seen = await post_audio(
        lambda request: httpx.Response(200, json={"transcript": "where is my order"})
    )
    assert status == 200
    assert body == {"text": "where is my order"}
    assert len(seen) == 1
    assert seen[0].headers["api-subscription-key"] == "test-key"
    assert b'filename="clip.webm"' in seen[0].content


@pytest.mark.parametrize("upstream", [401, 403, 404, 500, 503])
async def test_sarvam_server_and_auth_failures_become_502(
    post_audio: Callable[..., Any], upstream: int
) -> None:
    status, body, _ = await post_audio(lambda request: httpx.Response(upstream, text="nope"))
    assert status == 502
    assert body == {"detail": "Transcription failed"}


@pytest.mark.parametrize("upstream", [400, 413, 415, 422, 429])
async def test_sarvam_errors_about_the_audio_or_rate_are_passed_on(
    post_audio: Callable[..., Any], upstream: int
) -> None:
    status, body, _ = await post_audio(lambda request: httpx.Response(upstream, text="bad audio"))
    assert status == upstream
    assert body == {"detail": "Transcription failed"}


async def test_unreachable_sarvam_is_502_not_500(post_audio: Callable[..., Any]) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    status, body, _ = await post_audio(refuse)
    assert status == 502
    assert body == {"detail": "Transcription service unreachable"}


async def test_missing_api_key_keeps_its_own_message(post_audio: Callable[..., Any]) -> None:
    status, body, seen = await post_audio(
        lambda request: httpx.Response(200, json={"transcript": "x"}), api_key=None
    )
    assert status == 500
    assert body == {"detail": "SARVAM_API_KEY not configured"}
    assert seen == []


async def test_non_json_success_body_is_502(post_audio: Callable[..., Any]) -> None:
    status, body, _ = await post_audio(lambda request: httpx.Response(200, text="<html>oops"))
    assert status == 502
    assert body == {"detail": "Transcription failed"}


@pytest.mark.parametrize("payload", [{"transcript": None}, {}, ["not", "a", "dict"]])
async def test_missing_transcript_is_empty_text(
    post_audio: Callable[..., Any], payload: Any
) -> None:
    status, body, _ = await post_audio(lambda request: httpx.Response(200, json=payload))
    assert status == 200
    assert body == {"text": ""}
