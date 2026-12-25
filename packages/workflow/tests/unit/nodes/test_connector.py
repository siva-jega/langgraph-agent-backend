"""Unit tests for ConnectorStepExecutor."""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock

from workflow_service.engine.nodes.connector import ConnectorStepExecutor


def _make_tool(return_value=None):
    tool = MagicMock()
    tool.name = "test_action"
    tool.ainvoke = AsyncMock(return_value=return_value or {"result": "ok"})
    return tool


def _make_registry(tool=None):
    reg = MagicMock()
    reg.get_tool_by_name.return_value = tool
    reg.get_tools_by_provider.return_value = []
    reg.get_provider_names.return_value = ["test-provider"]
    return reg


def _make_config(params=None, workspace_id="ws-1", user_id="u-1"):
    return {
        "provider": "test-provider",
        "action": "test_action",
        "params": params or {},
        "workspaceId": workspace_id,
        "userId": user_id,
    }


async def test_params_passed_to_tool_without_resolving_again(monkeypatch) -> None:
    """The DAG resolves expressions; {{ }} text left in params reaches the tool as is."""
    tool = _make_tool({"data": "value"})
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry(tool))
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps",
        AsyncMock(return_value=[]),
    )

    ctx = {"trigger": {"output": {"orderId": "ORD-1"}}}
    config = _make_config(
        params={"order_id": "ORD-1", "note": "{{ $trigger.output.orderId }}"}
    )

    await ConnectorStepExecutor().execute(config, ctx)

    tool.ainvoke.assert_called_once()
    call_params = tool.ainvoke.call_args[0][0]
    assert call_params == {"order_id": "ORD-1", "note": "{{ $trigger.output.orderId }}"}


async def test_runnable_config_assembled_with_workspace_and_user(monkeypatch) -> None:
    tool = _make_tool()
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry(tool))
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps",
        AsyncMock(return_value=[]),
    )

    await ConnectorStepExecutor().execute(_make_config(workspace_id="ws-abc", user_id="u-xyz"), {})

    runnable_config = tool.ainvoke.call_args[0][1]
    assert runnable_config["configurable"]["workspace_id"] == "ws-abc"
    assert runnable_config["configurable"]["user_id"] == "u-xyz"


async def test_apps_fetched_when_absent_from_config(monkeypatch) -> None:
    tool = _make_tool()
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry(tool))
    fetch_apps = AsyncMock(return_value=[{"slug": "shopify", "id": "app-1"}])
    monkeypatch.setattr("workflow_service.engine.nodes.connector._fetch_workspace_apps", fetch_apps)

    config = _make_config(workspace_id="ws-1")
    # No 'apps' key in config → should trigger fetch
    await ConnectorStepExecutor().execute(config, {})

    fetch_apps.assert_called_once_with("ws-1")


async def test_apps_not_fetched_when_provided_in_config(monkeypatch) -> None:
    tool = _make_tool()
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry(tool))
    fetch_apps = AsyncMock(return_value=[])
    monkeypatch.setattr("workflow_service.engine.nodes.connector._fetch_workspace_apps", fetch_apps)

    config = {**_make_config(), "apps": [{"slug": "shopify"}]}
    await ConnectorStepExecutor().execute(config, {})

    fetch_apps.assert_not_called()


async def test_dict_result_returned_directly(monkeypatch) -> None:
    tool = _make_tool({"status": "shipped"})
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry(tool))
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps", AsyncMock(return_value=[])
    )

    result = await ConnectorStepExecutor().execute(_make_config(), {})
    assert result == {"status": "shipped"}


async def test_tuple_result_normalized(monkeypatch) -> None:
    tool = _make_tool(("content text", {"artifact": "data"}))
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry(tool))
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps", AsyncMock(return_value=[])
    )

    result = await ConnectorStepExecutor().execute(_make_config(), {})
    assert "content" in result
    assert "artifact" in result


async def test_list_result_normalized(monkeypatch) -> None:
    tool = _make_tool([1, 2, 3])
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry(tool))
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps", AsyncMock(return_value=[])
    )

    result = await ConnectorStepExecutor().execute(_make_config(), {})
    assert result == {"items": [1, 2, 3]}


async def test_str_result_normalized(monkeypatch) -> None:
    tool = _make_tool("plain string")
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry(tool))
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps", AsyncMock(return_value=[])
    )

    result = await ConnectorStepExecutor().execute(_make_config(), {})
    assert result == {"result": "plain string"}


async def test_pydantic_model_inside_tuple_normalized(monkeypatch) -> None:
    """Pydantic model returned as part of a (content, artifact) tuple is serialized via model_dump."""
    from pydantic import BaseModel

    class FakeModel(BaseModel):
        value: int = 42

    tool = _make_tool(("text content", FakeModel()))
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry(tool))
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps", AsyncMock(return_value=[])
    )

    result = await ConnectorStepExecutor().execute(_make_config(), {})
    assert result["content"] == "text content"
    assert result["artifact"] == {"value": 42}


async def test_missing_provider_or_action_raises(monkeypatch) -> None:
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", _make_registry())
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps", AsyncMock(return_value=[])
    )

    with pytest.raises(ValueError, match="provider"):
        await ConnectorStepExecutor().execute({"provider": "", "action": ""}, {})


async def test_unknown_action_raises(monkeypatch) -> None:
    reg = _make_registry(tool=None)
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", reg)
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps", AsyncMock(return_value=[])
    )

    with pytest.raises(ValueError, match="not found"):
        await ConnectorStepExecutor().execute(
            {"provider": "shopify", "action": "nonexistent_action"},
            {},
        )


# ── Tool names shared by several providers (real registry, mocked clients) ────


async def test_woocommerce_step_queries_woocommerce_not_shopify(monkeypatch) -> None:
    """Shopify and WooCommerce both define get_order_status; `provider` decides which one runs."""
    woo = "common.tools.providers.woocommerce.tools"
    creds = {"store_url": "https://shop.example", "consumer_key": "ck", "consumer_secret": "cs"}
    woo_request = AsyncMock(return_value={"id": 1234, "number": "1234", "status": "processing"})
    shopify_creds = AsyncMock(return_value=None)
    monkeypatch.setattr(f"{woo}.get_woocommerce_credentials", AsyncMock(return_value=creds))
    monkeypatch.setattr(f"{woo}.make_woocommerce_request", woo_request)
    monkeypatch.setattr("common.tools.providers.shopify.tools.get_shopify_credentials", shopify_creds)

    result = await ConnectorStepExecutor().execute(
        {
            "provider": "woocommerce",
            "action": "get_order_status",
            "params": {"order_id": "1234"},
            "userId": "u-1",
            "apps": [{"id": "shop-1", "slug": "shopify"}, {"id": "woo-1", "slug": "woocommerce"}],
        },
        {},
    )

    assert woo_request.await_args.kwargs["endpoint"] == "orders/1234"
    shopify_creds.assert_not_awaited()
    assert "Found order status for #1234" in result["result"]


async def test_hubspot_ticket_step_creates_the_ticket_in_hubspot_not_zendesk(monkeypatch) -> None:
    """Zendesk and HubSpot both define create_ticket; with both connected the ticket must not go to Zendesk."""
    hubspot = "common.tools.providers.hubspot.tools"
    zendesk = "common.tools.providers.zendesk.tools"
    hubspot_request = AsyncMock(return_value={"id": "hs-1"})
    zendesk_request = AsyncMock(return_value={"ticket": {"id": 7}})
    monkeypatch.setattr(f"{hubspot}.get_hubspot_credentials", AsyncMock(return_value=MagicMock(token="hs-token")))
    monkeypatch.setattr(f"{hubspot}.make_hubspot_request", hubspot_request)
    zendesk_creds = MagicMock(token="zd-token", metadata={"subdomain": "acme", "email": "ops@example.com"})
    monkeypatch.setattr(f"{zendesk}.get_zendesk_credentials", AsyncMock(return_value=zendesk_creds))
    monkeypatch.setattr(f"{zendesk}.make_zendesk_request", zendesk_request)

    await ConnectorStepExecutor().execute(
        {
            "provider": "hubspot",
            "action": "create_ticket",
            "params": {
                "user_email": "jo@example.com",
                "user_name": "Jo",
                "summary": "Damaged item",
                "description": "Box arrived crushed",
            },
            "userId": "u-1",
            "apps": [{"id": "zd-1", "slug": "zendesk"}, {"id": "hs-1", "slug": "hubspot"}],
        },
        {},
    )

    zendesk_request.assert_not_awaited()
    hubspot_request.assert_awaited_once()
    assert hubspot_request.await_args.kwargs["url"].endswith("/crm/v3/objects/tickets")
