"""Shopify get_order_status: the order number or email from the conversation must not be able to
change the Shopify search it is put into (and so return other customers' orders)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from common.tools.providers.shopify.tools import (
    _normalize_customer_email,
    _normalize_order_reference,
    get_order_status,
)

_TOOLS = "common.tools.providers.shopify.tools"
_CONFIG = {"configurable": {"user_id": "user-1", "apps": [{"slug": "shopify", "id": "shop-1"}]}}
_CREDS = SimpleNamespace(error=None, token="shpat_test", metadata={"shop_domain": "shop.myshopify.com"})


def _order_node(number: int) -> dict:
    return {
        "id": f"gid://shopify/Order/{number}0000",
        "name": f"#{number}",
        "displayFinancialStatus": "PAID",
        "displayFulfillmentStatus": "FULFILLED",
        "createdAt": "2026-12-01T10:00:00Z",
        "totalPriceSet": {"shopMoney": {"amount": "49.00", "currencyCode": "USD"}},
        "fulfillmentOrders": {"nodes": []},
        "fulfillments": [],
    }


def _orders_response(*numbers: int) -> dict:
    return {"data": {"orders": {"edges": [{"node": _order_node(n)} for n in numbers]}}}


async def _call(args: dict, responses: list[dict] | None = None):
    """Invoke the tool as the agent does; return (ToolMessage, request mock, credentials mock)."""
    request = AsyncMock(side_effect=responses or [])
    credentials = AsyncMock(return_value=_CREDS)
    with (
        patch(f"{_TOOLS}.get_shopify_credentials", credentials),
        patch(f"{_TOOLS}.make_shopify_request", request),
    ):
        message = await get_order_status.ainvoke(
            {"name": "get_order_status", "args": args, "id": "call-1", "type": "tool_call"},
            config=_CONFIG,
        )
    return message, request, credentials


def _search_queries(request: AsyncMock) -> list[str]:
    """The `orders(query:)` search strings sent, in order (ID lookups have no `query` variable)."""
    return [c.kwargs["variables"]["query"] for c in request.await_args_list if "query" in c.kwargs["variables"]]


# ── _normalize_customer_email ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("jo@example.com", "jo@example.com"),
        ("  Jo.Smith+orders@Example.co.uk \n", "Jo.Smith+orders@Example.co.uk"),
        ("o'brien@example.ie", "o'brien@example.ie"),
        ("first_last-99@mail-host.example.org", "first_last-99@mail-host.example.org"),
    ],
)
def test_normalize_customer_email_accepts_a_plain_address(raw: str, expected: str) -> None:
    assert _normalize_customer_email(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "*",
        "jo*@example.com",
        "jo@example.com OR status:any",
        "jo@example.com OR email:*",
        "jo@example.com -status:cancelled",
        "jo@example.com financial_status:paid",
        'jo"@example.com',
        'jo@example.com" OR "a',
        "jo\\@example.com",
        "(jo@example.com)",
        "email:jo@example.com",
        "jo@example.com, mo@example.com",
        "jo@example",
        "@example.com",
        "jo@",
        "jo@@example.com",
        "jo@-example.com",
        "a" * 250 + "@example.com",
    ],
)
def test_normalize_customer_email_rejects_anything_but_one_plain_address(raw: str) -> None:
    assert _normalize_customer_email(raw) is None


# ── _normalize_order_reference ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1001", "1001"),
        ("#1001", "#1001"),
        ("  #1001 ", "#1001"),
        ("# 1001", "#1001"),
        ("1001-A", "1001-A"),
        ("SO1001", "SO1001"),
        ("gid://shopify/Order/5678901234", "gid://shopify/Order/5678901234"),
    ],
)
def test_normalize_order_reference_accepts_ids_and_order_numbers(raw: str, expected: str) -> None:
    assert _normalize_order_reference(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "  ",
        "*",
        "#1*",
        "1001 OR name:*",
        "1001 2002",
        "order 1001",
        '1001"',
        "1001\\",
        "name:1001",
        "(1001)",
        "'1001'",
        "gid://shopify/Customer/1",
        "gid://shopify/Order/1 OR x",
        "1" * 65,
    ],
)
def test_normalize_order_reference_rejects_search_syntax(raw: str) -> None:
    assert _normalize_order_reference(raw) is None


# ── get_order_status: customer email ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_email_lookup_sends_one_quoted_email_term() -> None:
    message, request, _ = await _call({"customer_email": " jo@example.com "}, [_orders_response(1001, 1002)])

    assert _search_queries(request) == ['email:"jo@example.com"']
    assert request.await_args.kwargs["variables"]["first"] == 20
    assert [o["name"] for o in message.artifact["data"]] == ["#1001", "#1002"]
    assert "Found 2 order(s) for jo@example.com" in message.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "email",
    ["*", "jo@example.com OR status:any", "jo@example.com OR email:*", "jo* @example.com", "jo@example.com)"],
)
async def test_email_that_would_widen_the_search_is_rejected_without_a_request(email: str) -> None:
    message, request, credentials = await _call({"customer_email": email})

    request.assert_not_awaited()
    credentials.assert_not_awaited()
    assert message.artifact == []
    assert "success=False" in message.content
    assert "not a valid email address" in message.content


@pytest.mark.asyncio
async def test_blank_order_id_and_email_asks_for_one() -> None:
    message, request, credentials = await _call({"order_id": "  ", "customer_email": " "})

    request.assert_not_awaited()
    credentials.assert_not_awaited()
    assert "Provide either order_id or customer_email." in message.content


# ── get_order_status: order ID / order number ─────────────────────────────────


@pytest.mark.asyncio
async def test_numeric_order_id_falls_back_to_a_quoted_order_number_search() -> None:
    message, request, _ = await _call(
        {"order_id": "1001"},
        [{"data": {"order": None}}, _orders_response(1001)],
    )

    assert request.await_args_list[0].kwargs["variables"] == {"orderId": "gid://shopify/Order/1001"}
    assert _search_queries(request) == ['name:"1001"']
    assert request.await_args.kwargs["variables"]["first"] == 1
    assert message.artifact["data"]["name"] == "#1001"
    assert "success=True" in message.content


@pytest.mark.asyncio
async def test_hash_prefixed_order_number_is_searched_quoted() -> None:
    invalid_id = {"errors": [{"message": "Variable $orderId of type ID! was provided invalid value"}]}
    message, request, _ = await _call({"order_id": " # 1001 "}, [invalid_id, _orders_response(1001)])

    assert _search_queries(request) == ['name:"#1001"']
    assert message.artifact["data"]["name"] == "#1001"


@pytest.mark.asyncio
async def test_missing_order_gid_is_not_searched_as_an_order_number() -> None:
    message, request, _ = await _call({"order_id": "gid://shopify/Order/42"}, [{"data": {"order": None}}])

    assert request.await_count == 1
    assert request.await_args.kwargs["variables"] == {"orderId": "gid://shopify/Order/42"}
    assert message.artifact == []
    assert "No order was found matching 'gid://shopify/Order/42'" in message.content


@pytest.mark.asyncio
@pytest.mark.parametrize("order_id", ["*", "1001 OR name:*", "1001 email:*", "order 1001", "#1*", '1001"'])
async def test_order_number_that_would_widen_the_search_is_rejected_without_a_request(order_id: str) -> None:
    message, request, credentials = await _call({"order_id": order_id})

    request.assert_not_awaited()
    credentials.assert_not_awaited()
    assert message.artifact == []
    assert "success=False" in message.content
    assert "not a valid order ID or order number" in message.content
