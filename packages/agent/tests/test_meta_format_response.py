"""Plain-text formatting shared by the Messenger and Instagram adapters.

Neither channel renders markdown, so emphasis markers are removed. Underscores
and asterisks that are part of a link, an email address or an identifier are not
emphasis and must reach the customer unchanged.
"""

import pytest

from app.modules.channels.providers.meta.instagram.adapter import InstagramAdapter
from app.modules.channels.providers.meta.messenger.adapter import MessengerAdapter
from app.modules.channels.schemas import (
    InboundMessagePayload,
    InboundSender,
    NormalizedInboundMessage,
)


@pytest.fixture(params=[MessengerAdapter, InstagramAdapter], ids=["messenger", "instagram"])
def provider(request):
    return request.param()


def _format(provider, text: str) -> str:
    inbound = NormalizedInboundMessage(
        id="inbound-1",
        timestamp="2026-05-11T00:00:00Z",
        channel=provider.channel,
        agentId="agent-1",
        integrationId="integration-1",
        workspaceId="workspace-1",
        chatId="chat-1",
        sender=InboundSender(id="sender-1"),
        message=InboundMessagePayload(text="hello", messageId="message-1"),
    )
    return provider.format_response(text, inbound, {})


@pytest.mark.parametrize(
    "text",
    [
        "See https://shop.example/products/my_blue_shirt?utm_source=ig&utm_medium=dm",
        "Track it here: https://track.example/?order_id=12&token=a_b_c.",
        # Markers next to punctuation inside a link look like emphasis on their own.
        "https://cdn.example/_next_/image?sig=-_aZ9-x_-q",
        "[Blue shirt](https://shop.example/my_blue_shirt)",
        "Order at shop.example/my_blue_shirt",
        "Write to john_doe_smith@example.com",
        "Use code WELCOME_10_OFF at checkout",
        "The box is 10*12*5 cm",
        "Paid with card **** 1234",
        "2 * 3 * 4 = 24",
        "Free shipping* on orders over $50. *Terms apply",
        "* Cotton\n* Linen",
    ],
)
def test_text_without_emphasis_is_unchanged(provider, text):
    assert _format(provider, text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("**Bold**, *it*, __b__ and _i_", "Bold, it, b and i"),
        ("***Both***", "Both"),
        ("**Bold _nested_ text**", "Bold nested text"),
        ("_**Nested**_", "Nested"),
        ("_*Nested*_", "Nested"),
        ("**Price: **$20 **Size:** M", "Price: $20 Size: M"),
        ("**Returns:\n30 days**", "Returns:\n30 days"),
        ("**Note: ships Monday", "Note: ships Monday"),
        ("**Price:**₹2,499", "Price:₹2,499"),
        ("* *Cotton* shirt\n* **Linen** shirt", "* Cotton shirt\n* Linen shirt"),
        ("## **Sizes**\nS and M", "Sizes\nS and M"),
        ("这款*纯棉*衬衫_有货_。", "这款纯棉衬衫有货。"),
    ],
)
def test_emphasis_markers_are_removed(provider, text, expected):
    assert _format(provider, text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("**https://shop.example/my_blue_shirt**", "https://shop.example/my_blue_shirt"),
        ("_https://shop.example/my_blue_shirt_.", "https://shop.example/my_blue_shirt."),
        (
            "**Shirt: https://shop.example/a_b_c** and *hat: https://shop.example/d_e_f*",
            "Shirt: https://shop.example/a_b_c and hat: https://shop.example/d_e_f",
        ),
        (
            "**[Shirt](https://shop.example/a_b_c)** in *blue*",
            "[Shirt](https://shop.example/a_b_c) in blue",
        ),
        ("https://track.example/Zx9_, arriving _today_.", "https://track.example/Zx9_, arriving today."),
    ],
)
def test_emphasis_near_a_link_is_removed_without_changing_the_link(provider, text, expected):
    assert _format(provider, text) == expected


@pytest.mark.parametrize(
    "quick_replies",
    [
        "QUICK_REPLIES: Browse products || Track my order",
        "QUICK_REPLIES: *Browse products* || Track my order",
        "**QUICK_REPLIES:** Browse products || Track my order",
    ],
)
def test_quick_replies_line_is_never_sent_to_the_customer(provider, quick_replies):
    assert _format(provider, f"It ships today.\n{quick_replies}") == "It ships today."
