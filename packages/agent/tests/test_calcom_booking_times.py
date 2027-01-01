"""Cal.com tools must show booking times in the attendee's timezone, not raw UTC.

Cal.com v2 returns booking times as ``start`` in UTC (``...Z``). Before this fix the
tools read a ``startTime`` field Cal.com never sends and formatted UTC times without
converting or labelling them, so a 3:00 PM IST meeting was reported as "09:30 AM".
"""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from common.tools.providers.calcom.tools import (
    _format_display_time,
    book_meeting_calcom,
    list_bookings_calcom,
    reschedule_booking_calcom,
)

_TOOLS = "common.tools.providers.calcom.tools"
_CONFIG = {"configurable": {"user_id": "user-1", "apps_config": [{"slug": "calcom", "id": "cal-1"}]}}


async def _invoke(tool: Any, args: dict, responses: dict[str, Any]):
    """Run a Cal.com tool as the agent does, answering each endpoint from ``responses``.

    Returns (ToolMessage, request mock, confirmation-email mock).
    """

    async def fake_request(_token: str, method: str, endpoint: str, **_kwargs: Any) -> Any:
        for prefix, response in responses.items():
            if f"{method} {endpoint}".startswith(prefix):
                return response
        raise AssertionError(f"unexpected Cal.com call: {method} {endpoint}")

    request = AsyncMock(side_effect=fake_request)
    email = AsyncMock()
    with (
        patch(f"{_TOOLS}._get_access_token_and_metadata", AsyncMock(return_value=("tok", {"username": "acme"}, None))),
        patch(f"{_TOOLS}._get_access_token", AsyncMock(return_value=("tok", None))),
        patch(f"{_TOOLS}.make_calcom_request", request),
        patch(f"{_TOOLS}._send_confirmation_email", email),
    ):
        message = await tool.ainvoke(
            {"name": tool.name, "args": args, "id": "call-1", "type": "tool_call"},
            config=_CONFIG,
        )
    return message, request, email


# ── _format_display_time ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "tz_name", "expected"),
    [
        ("2026-03-25T09:30:00Z", "Asia/Kolkata", "March 25, 2026 at 03:00 PM IST"),
        ("2026-03-25T09:30:00.000Z", "America/New_York", "March 25, 2026 at 05:30 AM EDT"),
        ("2026-03-25T15:00:00.000+05:30", "Europe/London", "March 25, 2026 at 09:30 AM GMT"),
        ("2026-03-25T09:30:00", "Asia/Kolkata", "March 25, 2026 at 03:00 PM IST"),  # no offset → UTC
    ],
)
def test_format_display_time_converts_to_the_requested_timezone(value: str, tz_name: str, expected: str) -> None:
    assert _format_display_time(value, tz_name) == expected


def test_format_display_time_falls_back_to_ist_for_an_unknown_timezone() -> None:
    assert _format_display_time("2026-03-25T09:30:00Z", "Mars/Olympus") == "March 25, 2026 at 03:00 PM UTC+05:30"


@pytest.mark.parametrize("value", ["", "not a date"])
def test_format_display_time_returns_unparseable_input_unchanged(value: str) -> None:
    assert _format_display_time(value, "Asia/Kolkata") == value


# ── list_bookings_calcom ──────────────────────────────────────────────────────


def _bookings_response(**booking: Any) -> dict:
    return {"status": "success", "data": [{"title": "Demo", "uid": "bk-1", "attendees": [{"name": "Asha"}], **booking}]}


async def test_list_bookings_shows_cal_com_utc_start_in_ist_by_default() -> None:
    message, _, _ = await _invoke(
        list_bookings_calcom, {}, {"GET /v2/bookings": _bookings_response(start="2026-03-25T09:30:00.000Z")}
    )
    assert "Demo — March 25, 2026 at 03:00 PM IST (attendees: Asha, uid: bk-1)" in message.content
    assert "09:30 AM" not in message.content


async def test_list_bookings_uses_the_given_timezone() -> None:
    message, _, _ = await _invoke(
        list_bookings_calcom,
        {"timezone_name": "America/New_York"},
        {"GET /v2/bookings": _bookings_response(start="2026-03-25T09:30:00.000Z")},
    )
    assert "March 25, 2026 at 05:30 AM EDT" in message.content


async def test_list_bookings_still_reads_a_legacy_start_time_field() -> None:
    message, _, _ = await _invoke(
        list_bookings_calcom, {}, {"GET /v2/bookings": _bookings_response(startTime="2026-03-25T09:30:00Z")}
    )
    assert "March 25, 2026 at 03:00 PM IST" in message.content


# ── reschedule_booking_calcom ─────────────────────────────────────────────────

_RESCHEDULE_ARGS = {"booking_uid": "bk-1", "new_date": "2026-03-26", "new_time": "4:00 PM"}


async def test_reschedule_reports_the_new_time_in_the_attendee_timezone() -> None:
    message, request, _ = await _invoke(
        reschedule_booking_calcom,
        _RESCHEDULE_ARGS,
        {"POST /v2/bookings/bk-1/reschedule": {"status": "success", "data": {"uid": "bk-2", "start": "2026-03-26T10:30:00.000Z"}}},
    )
    assert message.content == "Booking rescheduled to March 26, 2026 at 04:00 PM IST (uid: bk-2)."
    assert request.await_args.kwargs["json"]["start"] == "2026-03-26T10:30:00Z"
    assert message.artifact["data"]["startTime"] == "2026-03-26T10:30:00.000Z"


async def test_reschedule_without_a_start_in_the_response_still_reports_local_time() -> None:
    message, _, _ = await _invoke(
        reschedule_booking_calcom,
        _RESCHEDULE_ARGS,
        {"POST /v2/bookings/bk-1/reschedule": {"status": "success", "data": {"uid": "bk-2"}}},
    )
    assert message.content == "Booking rescheduled to March 26, 2026 at 04:00 PM IST (uid: bk-2)."


# ── book_meeting_calcom ───────────────────────────────────────────────────────


async def test_book_meeting_reports_and_emails_the_time_in_the_attendee_timezone() -> None:
    message, request, email = await _invoke(
        book_meeting_calcom,
        {"invitee_email": "asha@example.com", "date": "2026-03-25", "time": "3:00 PM"},
        {
            "GET /v2/event-types": {"data": [{"id": 7, "slug": "intro", "title": "Intro"}]},
            "GET /v2/slots": {"data": {"2026-03-25": [{"start": "2026-03-25T09:30:00.000Z"}]}},
            "POST /v2/bookings": {"status": "success", "data": {"uid": "bk-9", "start": "2026-03-25T09:30:00.000Z"}},
        },
    )
    assert message.content == "Meeting booked with asha@example.com on March 25, 2026 at 03:00 PM IST."
    assert email.await_args.kwargs["date_time_display"] == "March 25, 2026 at 03:00 PM IST"
    booking_call = request.await_args_list[-1]
    assert booking_call.kwargs["json"]["start"] == "2026-03-25T09:30:00Z"
    assert message.artifact["data"]["startTime"] == "2026-03-25T09:30:00.000Z"
