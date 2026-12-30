"""Persona generation page scrape: only public web pages are fetched, and only so much of them."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator, Callable

import httpx
import pytest

from app.modules.persona_generation import service
from app.modules.persona_generation.models import GeneratedPersona, GeneratePersonaRequest

PUBLIC_IP = "93.184.216.34"
PAGE = b"<html><head><style>p{}</style></head><body><p>Hand-made oak furniture</p></body></html>"


class _Server:
    """``httpx.MockTransport`` handler that records every request it receives."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self._handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)

    @property
    def urls(self) -> list[str]:
        return [str(r.url) for r in self.requests]


def _install(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
    dns: dict[str, list[str]] | None = None,
) -> _Server:
    """Route the service's HTTP client to ``handler`` and its DNS lookups to ``dns``."""
    server = _Server(handler)
    real_client = httpx.AsyncClient

    def client_factory(**kwargs: Any) -> httpx.AsyncClient:
        return real_client(transport=httpx.MockTransport(server), **kwargs)

    async def fake_resolve(host: str, port: int) -> list[str]:
        records = (dns or {}).get(host)
        if records is None:
            raise OSError(f"no DNS records for {host}")
        return records

    monkeypatch.setattr(service.httpx, "AsyncClient", client_factory)
    monkeypatch.setattr(service, "_resolve_host", fake_resolve)
    return server


def _ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=PAGE, headers={"content-type": "text/html; charset=utf-8"})


async def test_public_page_is_fetched_and_reduced_to_text(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _install(monkeypatch, _ok, {"shop.example": [PUBLIC_IP]})

    text = await service._fetch_page_text("https://shop.example/")

    assert text == "Hand-made oak furniture"
    assert server.urls == ["https://shop.example/"]
    assert server.requests[0].headers["user-agent"] == "Mozilla/5.0 PersonaBot"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9005/health",
        "http://localhost.localdomain.test/",  # resolves to loopback below
        "http://10.0.0.5/",
        "http://172.16.3.4/",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
        "http://100.64.0.1/",
        "http://0.0.0.0:6379/",
        "http://224.0.0.1/",
        "http://[::1]:5432/",
        "http://[fd00::1]/",
        "http://[fe80::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[64:ff9b::a9fe:a9fe]/",  # NAT64 form of 169.254.169.254
        "http://[::7f00:1]/",  # IPv4-compatible form of 127.0.0.1
    ],
)
async def test_internal_addresses_are_never_requested(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    server = _install(monkeypatch, _ok, {"localhost.localdomain.test": ["127.0.0.1"]})

    assert await service._fetch_page_text(url) == ""
    assert server.requests == []


@pytest.mark.parametrize(
    "records",
    [
        ["10.1.2.3"],
        [PUBLIC_IP, "10.1.2.3"],  # every record must be public, not just the first
        ["fe80::1%eth0"],
        [],
    ],
)
async def test_hostname_with_any_internal_record_is_refused(
    monkeypatch: pytest.MonkeyPatch, records: list[str]
) -> None:
    server = _install(monkeypatch, _ok, {"internal.shop.example": records})

    assert await service._fetch_page_text("https://internal.shop.example/") == ""
    assert server.requests == []


async def test_idn_hostname_is_resolved_in_the_form_httpx_connects_to(monkeypatch: pytest.MonkeyPatch) -> None:
    # httpx connects to the punycode name. getaddrinfo would re-encode the Unicode form with
    # IDNA 2003 and look up "strasse" instead; the "straße" record stands in for that lookup.
    server = _install(
        monkeypatch,
        _ok,
        {"straße.shop.example": [PUBLIC_IP], "xn--strae-oqa.shop.example": ["10.0.0.5"]},
    )

    assert await service._fetch_page_text("http://xn--strae-oqa.shop.example/") == ""
    assert await service._fetch_page_text("http://straße.shop.example/") == ""
    assert server.requests == []


async def test_unresolvable_host_returns_empty_text(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _install(monkeypatch, _ok, {})

    assert await service._fetch_page_text("https://no-such-shop.example/") == ""
    assert server.requests == []


async def test_redirect_to_metadata_service_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "shop.example":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, content=b"<p>ami-id instance-id iam/</p>")

    server = _install(monkeypatch, handler, {"shop.example": [PUBLIC_IP]})

    assert await service._fetch_page_text("https://shop.example/") == ""
    assert server.urls == ["https://shop.example/"]


async def test_redirect_to_hostname_resolving_internally_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"location": "http://intranet.shop.example/"})

    server = _install(monkeypatch, handler, {"shop.example": [PUBLIC_IP], "intranet.shop.example": ["192.168.0.10"]})

    assert await service._fetch_page_text("https://shop.example/") == ""
    assert server.urls == ["https://shop.example/"]


async def test_redirect_to_non_http_scheme_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _install(
        monkeypatch,
        lambda request: httpx.Response(302, headers={"location": "file:///etc/passwd"}),
        {"shop.example": [PUBLIC_IP]},
    )

    assert await service._fetch_page_text("https://shop.example/") == ""
    assert server.urls == ["https://shop.example/"]


async def test_public_redirects_are_followed_including_relative_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "shop.example":
            return httpx.Response(301, headers={"location": "https://www.shop.example/home"})
        if request.url.path == "/home":
            return httpx.Response(302, headers={"location": "/about-us?ref=home"})
        return _ok(request)

    server = _install(monkeypatch, handler, {"shop.example": [PUBLIC_IP], "www.shop.example": ["2606:4700::1111"]})

    assert await service._fetch_page_text("https://shop.example/") == "Hand-made oak furniture"
    assert server.urls == [
        "https://shop.example/",
        "https://www.shop.example/home",
        "https://www.shop.example/about-us?ref=home",
    ]


async def test_redirect_loop_gives_up(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _install(
        monkeypatch,
        lambda request: httpx.Response(302, headers={"location": "/again"}),
        {"shop.example": [PUBLIC_IP]},
    )

    assert await service._fetch_page_text("https://shop.example/") == ""
    assert len(server.requests) == service._MAX_REDIRECTS + 1


async def test_error_status_returns_empty_text(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, lambda request: httpx.Response(503), {"shop.example": [PUBLIC_IP]})

    assert await service._fetch_page_text("https://shop.example/") == ""


async def test_large_page_download_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    chunk = b"<p>" + b"a" * 65_530 + b"</p>"
    sent = 0

    async def endless_body() -> AsyncIterator[bytes]:
        nonlocal sent
        for _ in range(10_000):  # ~650 MB if read to the end
            sent += len(chunk)
            yield chunk

    monkeypatch.setattr(service, "_PAGE_BYTE_LIMIT", 200_000)
    _install(
        monkeypatch,
        lambda request: httpx.Response(200, content=endless_body(), headers={"content-type": "text/html"}),
        {"shop.example": [PUBLIC_IP]},
    )

    text = await service._fetch_page_text("https://shop.example/")

    assert text.startswith("a" * 100)
    assert len(text) <= service._PAGE_TEXT_CHAR_LIMIT
    assert sent <= 200_000 + len(chunk)


async def test_slow_page_hits_the_overall_deadline(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def trickle() -> AsyncIterator[bytes]:
        while True:
            await asyncio.sleep(0.01)
            yield b"a"

    monkeypatch.setattr(service, "_PAGE_FETCH_DEADLINE_S", 0.2)
    _install(
        monkeypatch,
        lambda request: httpx.Response(200, content=trickle()),
        {"shop.example": [PUBLIC_IP]},
    )

    with caplog.at_level("WARNING", logger=service.logger.name):
        assert await service._fetch_page_text("https://shop.example/") == ""
    assert "persona scrape failed for https://shop.example/: TimeoutError" in caplog.text


def test_script_left_open_by_the_byte_cap_is_not_kept_as_text() -> None:
    page = "<p>Oak tables</p><style>p{color:red}</style><script>var cart = {items: []}; function add("

    assert service._extract_text(page) == "Oak tables"


async def test_generate_persona_still_runs_when_a_url_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _install(monkeypatch, _ok, {"shop.example": [PUBLIC_IP]})
    seen: list[list[Any]] = []

    class _FakeModel:
        async def ainvoke(self, messages: list[Any], config: Any = None) -> GeneratedPersona:
            seen.append(messages)
            return GeneratedPersona(personaName="Oakley", personaDescription="You are Oakley.")

    monkeypatch.setattr(service, "_get_model", lambda: _FakeModel())
    req = GeneratePersonaRequest(
        homepageUrl="https://shop.example/",
        aboutPageUrl="http://169.254.169.254/latest/meta-data/",
        role="Sales assistant",
        targetAudience="Home owners",
        responseStyle="friendly",
    )

    persona = await service.generate_persona(req)

    assert persona.personaName == "Oakley"
    assert server.urls == ["https://shop.example/"]
    user_message = seen[0][1].content
    assert "Homepage excerpt (https://shop.example/):\nHand-made oak furniture" in user_message
    assert "About-page excerpt" not in user_message
