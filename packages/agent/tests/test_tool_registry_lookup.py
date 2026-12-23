"""Tool names repeat across providers, so a lookup that knows the provider must return that provider's tool."""

import pytest

from app.modules.evals.tool_stubs import CapturedToolCalls, stubbed_write_tools
from common.tools.providers.custom_skills.tools import _resolve_registry_tool
from common.tools.registry import registry

_SHARED_NAMES = [
    ("get_products", "shopify"),
    ("get_products", "woocommerce"),
    ("get_order_status", "shopify"),
    ("get_order_status", "woocommerce"),
    ("create_ticket", "zendesk"),
    ("create_ticket", "hubspot"),
]


def _module(tool) -> str:
    return tool.coroutine.__module__


@pytest.mark.parametrize("slug", registry.get_provider_names())
def test_every_provider_tool_resolves_to_itself_when_the_provider_is_given(slug: str) -> None:
    for tool in registry.get_tools_by_provider(slug):
        assert registry.get_tool_by_name(tool.name, slug) is tool, tool.name


@pytest.mark.parametrize(("name", "slug"), _SHARED_NAMES)
def test_shared_tool_name_resolves_to_the_requested_provider(name: str, slug: str) -> None:
    assert f".providers.{slug}." in _module(registry.get_tool_by_name(name, slug))


def test_provider_slug_ignores_case_and_whitespace() -> None:
    assert ".providers.woocommerce." in _module(registry.get_tool_by_name("get_products", " WooCommerce "))


@pytest.mark.parametrize("slug", [None, "", "not_a_provider", "slack"])
def test_lookup_falls_back_to_any_provider(slug: str | None) -> None:
    """No slug, an unknown slug, or a provider without that tool keeps the first-registered match."""
    assert ".providers.shopify." in _module(registry.get_tool_by_name("get_products", slug))


def test_unknown_tool_name_returns_none() -> None:
    assert registry.get_tool_by_name("no_such_tool", "shopify") is None


@pytest.mark.parametrize("tool_name", ["create_ticket", "Create Ticket"])
def test_skill_flow_tool_resolves_within_its_app(tool_name: str) -> None:
    """use_skill flows store an appSlug plus either the tool id or its display name."""
    assert ".providers.hubspot." in _module(_resolve_registry_tool(registry, "hubspot", tool_name))


async def test_eval_stub_still_applies_when_the_provider_is_given() -> None:
    """Evals must never create real tickets, whichever way the tool is looked up."""
    captured = CapturedToolCalls()
    with stubbed_write_tools(captured):
        stub = registry.get_tool_by_name("create_ticket", "hubspot")
        await stub.ainvoke({"summary": "Damaged item"})
        read_tool = registry.get_tool_by_name("get_order_status", "woocommerce")

    assert captured.calls == [{"name": "create_ticket", "args": {"summary": "Damaged item"}}]
    assert ".providers.woocommerce." in _module(read_tool)
