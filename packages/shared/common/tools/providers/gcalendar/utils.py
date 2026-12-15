"""Utility functions for Google Calendar integration."""

import asyncio
from typing import Optional, Any, List

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from common.integration import get_token
from common.tools.utils.google_api import execute_google_request
from common.modules.token import TokenResponse
import logging
from .models import CalendarEvent

logger = logging.getLogger(__name__)

_semaphore = asyncio.Semaphore(5)


async def get_gcalendar_credentials(user_id: str, connectorId: str | None = None) -> Optional[TokenResponse]:
    """Get Google Calendar credentials from token service."""
    try:
        user_data = await get_token().get_user_data(
            user_id=user_id, connector_name="googlecalendar", connectorId=connectorId, needs_refresh=True
        )
        return user_data
    except Exception as e:
        logger.error(f"Error getting Google Calendar credentials: {str(e)}")
        return None


def build_gcalendar_service(access_token: str):
    """Build Google Calendar service instance from access token."""
    credentials = Credentials(token=access_token)
    return build("calendar", "v3", credentials=credentials, cache_discovery=False)


async def execute_gcalendar_request(request: Any) -> Any:
    """Execute a Google Calendar API request off the event loop, retrying transient failures."""
    return await execute_google_request(request, api_name="Google Calendar", semaphore=_semaphore)


def process_event(event: dict) -> CalendarEvent:
    """Process raw Google Calendar event into CalendarEvent object."""
    start = event.get("start", {})
    end = event.get("end", {})
    start_time = start.get("dateTime", start.get("date", "Unknown"))
    end_time = end.get("dateTime", end.get("date", "Unknown"))
    attendees = [a.get("email", "Unknown") for a in event.get("attendees", [])]
    organizer_email = event.get("organizer", {}).get("email", "Unknown")
    html_link = event.get("htmlLink", "")
    meet_link = event.get("hangoutLink")
    if not meet_link:
        conference_data = event.get("conferenceData", {})
        entry_points = conference_data.get("entryPoints", [])
        for ep in entry_points:
            if ep.get("entryPointType") == "video" and ep.get("uri"):
                meet_link = ep["uri"]
                break
    return CalendarEvent(
        summary=event.get("summary", "No Title"),
        organizer_email=organizer_email,
        start_time=start_time,
        end_time=end_time,
        location=event.get("location", "Unknown"),
        description=event.get("description", "No Description"),
        attendees=attendees,
        id=event.get("id", "Unknown"),
        html_link=html_link,
        meet_link=meet_link,
    )


def process_events(events: List[dict]) -> List[CalendarEvent]:
    """Process a list of raw Google Calendar events into CalendarEvent objects."""
    return [process_event(e) for e in events]
