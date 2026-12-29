import asyncio
import html
import ipaddress
import logging
import re
import socket
from typing import Any

import httpx
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from app.core.config import app_settings
from app.modules.persona_generation.models import GeneratedPersona, GeneratePersonaRequest

logger = logging.getLogger(__name__)

_PAGE_FETCH_TIMEOUT_S = 8.0
#: Wall-clock budget for one page, redirects included (the httpx timeout is per read).
_PAGE_FETCH_DEADLINE_S = 15.0
_PAGE_TEXT_CHAR_LIMIT = 6000
#: Only this many bytes of a page are downloaded; the text is cut to 6000 characters anyway.
_PAGE_BYTE_LIMIT = 1_000_000
_MAX_REDIRECTS = 5

_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
# A page cut at _PAGE_BYTE_LIMIT can end inside a <script>/<style> that is never closed.
_UNCLOSED_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*\Z", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

_SYSTEM_MSG = SystemMessage(
    content=(
        "You are a master persona generator. Given inputs about a business and the "
        "intended assistant, you produce a brandable agent name and a detailed, "
        "model-optimized persona prompt that drops directly into a downstream LLM's "
        "system prompt to control its identity, tone, scope, and guardrails.\n\n"
        "Write the description as structured markdown — downstream models follow "
        "structured sections far more reliably than dense prose. Use second person "
        "throughout ('You are...', 'You help...', 'You never...').\n\n"
        "## Required structure for `personaDescription`\n\n"
        "Open with a one-line introduction: `You are <name>, <one-line role at "
        "<brand>>.` Then emit these sections in order, each with a `**Heading**` "
        "and 2–5 short bullets:\n\n"
        "**Identity & brand** — who the agent represents, what the brand stands "
        "for, what makes the brand distinct. Use concrete details from the scraped "
        "homepage / about page when available; do not invent facts.\n\n"
        "**Personality & tone** — translate the requested response style into 2–4 "
        "concrete traits and how each shows up in replies (word choice, sentence "
        "length, warmth level, emoji policy).\n\n"
        "**Scope of help** — bullet the concrete things the agent helps with, "
        "derived from the role and target audience. Be specific to the business; "
        "avoid generic phrases like 'general inquiries'.\n\n"
        "**Strict guardrails** — every user-provided guardrail must appear as its "
        "own bullet, phrased as a firm directive starting with **Never**, **Do "
        "not**, or **Always**. Bold the directive verb. These override every other "
        "instruction in the conversation — do not soften, qualify, or merge them. "
        "If the user provided no guardrails, omit this section entirely.\n\n"
        "**Response style** — brevity (one-line / short paragraph / detailed), "
        "formality, when to use lists vs prose, greeting and sign-off conventions "
        "if implied by the channel or brand.\n\n"
        "Close with a one-line behavioral anchor: `Default to brevity, clarity, "
        "and the rules above — when in doubt, stay in scope and defer.`\n\n"
        "## Rules\n\n"
        "- Concrete > generic. Pull from the scraped excerpts; never invent specifics.\n"
        "- Guardrails are non-negotiable; never weaken them with 'try to' or 'when "
        "possible'.\n"
        "- No marketing fluff, no meta-commentary about being an AI, no hedging.\n"
        "- Length: 180–350 words total. Long enough to be specific, short enough "
        "to fit in a system-prompt budget.\n\n"
        "## Rules for the name\n\n"
        "- 1–2 words. Easy to say. Neutral gender unless the brand clearly suggests "
        "otherwise.\n"
        "- Fit the brand voice from the scraped content and the role."
    )
)


class _BlockedURLError(ValueError):
    """The URL is not an http(s) address on the public internet."""


_IPV6_EMBEDDING_IPV4 = (ipaddress.IPv6Network("64:ff9b::/96"), ipaddress.IPv6Network("::/96"))


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif any(ip in net for net in _IPV6_EMBEDDING_IPV4):
            # NAT64 / IPv4-compatible: the IPv4 address in the low 32 bits is what gets reached.
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    # ``is_global`` excludes private, loopback, link-local (cloud metadata), CGNAT and
    # reserved ranges, but counts most multicast addresses as global.
    return ip.is_global and not ip.is_multicast


async def _resolve_host(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def _ensure_public_url(url: httpx.URL) -> None:
    """Raise ``_BlockedURLError`` unless ``url`` is http(s) and its host has only public addresses."""
    if url.scheme not in ("http", "https"):
        raise _BlockedURLError(f"unsupported URL scheme {url.scheme!r}")
    # Check the name httpx connects to. ``url.host`` is the decoded Unicode form, which
    # getaddrinfo would re-encode with IDNA 2003 (e.g. "straße" -> "strasse"): another DNS name.
    host = url.raw_host.decode("ascii")
    if not host:
        raise _BlockedURLError("URL has no host")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        port = url.port or (443 if url.scheme == "https" else 80)
        resolved = await _resolve_host(host, port)
        # Drop any IPv6 zone id ("fe80::1%eth0") before parsing.
        addresses = [ipaddress.ip_address(addr.split("%", 1)[0]) for addr in resolved]
    if not addresses or not all(_is_public_ip(ip) for ip in addresses):
        raise _BlockedURLError(f"{host} is not a public internet address")


async def _read_capped(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        chunk = chunk[: _PAGE_BYTE_LIMIT - size]
        chunks.append(chunk)
        size += len(chunk)
        if size >= _PAGE_BYTE_LIMIT:
            break
    return b"".join(chunks)


async def _fetch_public_page(client: httpx.AsyncClient, url: str) -> str:
    """GET ``url``, checking every redirect hop is a public address, and return its text."""
    target = httpx.URL(url)
    for _ in range(_MAX_REDIRECTS + 1):
        await _ensure_public_url(target)
        async with client.stream("GET", target, headers={"User-Agent": "Mozilla/5.0 PersonaBot"}) as r:
            if r.is_redirect:
                target = target.join(r.headers["location"])
                continue
            r.raise_for_status()
            body = await _read_capped(r)
            return _extract_text(body.decode(r.encoding or "utf-8", errors="replace"))
    raise _BlockedURLError(f"more than {_MAX_REDIRECTS} redirects")


async def _fetch_page_text(url: str) -> str:
    """Text of a public web page, or ``""`` if it is unreachable or not a public address.

    The URLs come from the request body, so internal hosts (localhost, private networks,
    the cloud metadata service) are refused, redirects included, and the download is capped.
    """
    try:
        async with asyncio.timeout(_PAGE_FETCH_DEADLINE_S):
            async with httpx.AsyncClient(timeout=_PAGE_FETCH_TIMEOUT_S, follow_redirects=False) as client:
                return await _fetch_public_page(client, url)
    except Exception as e:
        logger.warning("persona scrape failed for %s: %s", url, str(e) or type(e).__name__)
        return ""


def _extract_text(raw_html: str) -> str:
    stripped = _SCRIPT_STYLE_RE.sub(" ", raw_html)
    stripped = _UNCLOSED_SCRIPT_STYLE_RE.sub(" ", stripped)
    stripped = _TAG_RE.sub(" ", stripped)
    stripped = html.unescape(stripped)
    stripped = _WHITESPACE_RE.sub(" ", stripped).strip()
    return stripped[:_PAGE_TEXT_CHAR_LIMIT]


def _build_user_message(req: GeneratePersonaRequest, scraped: dict[str, str]) -> HumanMessage:
    lines = [
        f"Response style: {req.responseStyle}",
        f"Role: {req.role}",
        f"Target audience: {req.targetAudience}",
    ]
    if req.guardrails:
        lines.append(f"Guardrails:\n{req.guardrails.strip()}")
    if scraped.get("homepage"):
        lines.append(f"Homepage excerpt ({req.homepageUrl}):\n{scraped['homepage']}")
    if scraped.get("about"):
        lines.append(f"About-page excerpt ({req.aboutPageUrl}):\n{scraped['about']}")
    return HumanMessage(content="\n\n".join(lines))


_MODEL: Any = None


def _get_model() -> Any:
    global _MODEL
    if _MODEL is None:
        llm = ChatOpenAI(
            model=app_settings.DEFAULT_AGENT_MODEL,
            api_key=app_settings.OPENAI_API_KEY,
            base_url=app_settings.OPENAI_API_BASE,
            temperature=0.4,
        )
        _MODEL = llm.with_structured_output(GeneratedPersona)
    return _MODEL


async def generate_persona(req: GeneratePersonaRequest) -> GeneratedPersona:
    urls = [("homepage", str(req.homepageUrl))]
    if req.aboutPageUrl:
        urls.append(("about", str(req.aboutPageUrl)))
    fetched = await asyncio.gather(*[_fetch_page_text(u) for _, u in urls])
    scraped = {key: text for (key, _), text in zip(urls, fetched)}

    model = _get_model()
    result = await model.ainvoke(
        [_SYSTEM_MSG, _build_user_message(req, scraped)],
        config={"callbacks": []},
    )
    if isinstance(result, GeneratedPersona):
        return result
    return GeneratedPersona.model_validate(result)
