"""WooCommerce get_order_status: order IDs must stay inside the order route, and email lookups must
return only that customer's orders."""

from unittest.mock import AsyncMock, patch

import pytest

from common.tools.providers.woocommerce.tools import (
    _billing_email_matches,
    _normalize_order_id,
    get_order_status,
)

_TOOLS = "common.tools.providers.woocommerce.tools"
_CREDS = {"store_url": "https://shop.example", "consumer_key": "ck", "consumer_secret": "cs"}
_CONFIG = {"configurable": {"user_id": "user-1", "apps_config": [{"slug": "woocommerce", "id": "wc-1"}]}}


def _order(order_id: int, email: str | None, status: str = "processing") -> dict:
    order: dict = {
        "id": order_id,
        "number": str(order_id),
        "status": status,
        "date_created": "2026-12-01T10:00:00",
        "total": "49.00",
        "currency": "USD",
    }
    if email is not None:
        order["billing"] = {"email": email}
    return order


async def _call(args: dict, response: object = None):
    """Invoke the tool as the agent does; return (ToolMessage, request mock)."""
    request = AsyncMock(return_value=response)
    with (
        patch(f"{_TOOLS}.get_woocommerce_credentials", AsyncMock(return_value=_CREDS)),
        patch(f"{_TOOLS}.make_woocommerce_request", request),
    ):
        message = await get_order_status.ainvoke(
            {"name": "get_order_status", "args": args, "id": "call-1", "type": "tool_call"},
            config=_CONFIG,
        )
    return message, request


# ── _normalize_order_id ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1234", "1234"), ("#1234", "1234"), ("  #1234 ", "1234"), ("# 1234", "1234")],
)
def test_normalize_order_id_accepts_customer_facing_numbers(raw: str, expected: str) -> None:
    assert _normalize_order_id(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "#",
        "WC-1234",
        "12.5",
        "1234/notes",
        "../customers/5",
        "1234?_method=DELETE&force=true",
        "1234#frag",
        "١٢٣٤",  # non-ASCII digits are not valid in the WooCommerce route
    ],
)
def test_normalize_order_id_rejects_anything_but_digits(raw: str) -> None:
    assert _normalize_order_id(raw) is None


# ── _billing_email_matches ────────────────────────────────────────────────────


def test_billing_email_matches_is_exact_and_case_insensitive() -> None:
    assert _billing_email_matches(_order(1, "Jo@Example.com "), "jo@example.com")
    assert not _billing_email_matches(_order(2, "mojo@example.com"), "jo@example.com")


@pytest.mark.parametrize("order", [_order(1, None), _order(2, ""), {"billing": None}, {"billing": {"email": 5}}, "x"])
def test_billing_email_matches_ignores_orders_without_a_usable_email(order: object) -> None:
    assert not _billing_email_matches(order, "jo@example.com")


def test_billing_email_matches_never_matches_an_empty_email() -> None:
    assert not _billing_email_matches(_order(1, ""), "  ")


# ── get_order_status: order ID ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_hash_prefixed_order_id_requests_the_numeric_order() -> None:
    message, request = await _call({"order_id": " #1234 "}, response=_order(1234, "jo@example.com"))

    assert request.await_args.kwargs["endpoint"] == "orders/1234"
    assert message.artifact["data"]["id"] == "1234"
    assert "success=True" in message.content


@pytest.mark.asyncio
@pytest.mark.parametrize("order_id", ["1234?_method=DELETE&force=true", "../customers/5", "1234/notes", "WC-1234"])
async def test_non_numeric_order_id_is_rejected_without_a_request(order_id: str) -> None:
    message, request = await _call({"order_id": order_id})

    request.assert_not_awaited()
    assert message.artifact == []
    assert "success=False" in message.content
    assert "not a valid WooCommerce order number" in message.content


@pytest.mark.asyncio
async def test_blank_order_id_and_email_asks_for_one() -> None:
    message, request = await _call({"order_id": "  ", "customer_email": " "})

    request.assert_not_awaited()
    assert "Please provide an order ID or customer email" in message.content


# ── get_order_status: customer email ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_email_lookup_returns_only_that_customers_orders() -> None:
    search_results = [
        _order(10, "JO@example.com"),
        _order(11, "mojo@example.com"),  # substring match from WooCommerce `search`
        _order(12, None),  # matched on name or address, no billing email
        _order(13, "jo@example.com", status="completed"),
    ]
    message, request = await _call({"customer_email": " jo@example.com "}, response=search_results)

    assert request.await_args.kwargs["endpoint"] == "orders"
    assert request.await_args.kwargs["params"]["search"] == "jo@example.com"
    assert [o["id"] for o in message.artifact["data"]] == ["10", "13"]
    assert "Found 2 order(s) for jo@example.com" in message.content


@pytest.mark.asyncio
async def test_email_lookup_with_only_other_customers_orders_finds_nothing() -> None:
    message, _ = await _call(
        {"customer_email": "jo@example.com"},
        response=[_order(11, "mojo@example.com"), _order(14, "jo@example.com.au")],
    )

    assert message.artifact == []
    assert "success=False" in message.content
    assert "No orders found for jo@example.com" in message.content


@pytest.mark.asyncio
async def test_email_lookup_handles_a_non_list_response() -> None:
    message, _ = await _call({"customer_email": "jo@example.com"}, response={"code": "unexpected"})

    assert message.artifact == []
    assert "No orders found for jo@example.com" in message.content
