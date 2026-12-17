"""Utility functions for Outlook integration."""

import asyncio
from typing import Optional, Dict, Any
from common.integration import get_token
from common.modules.token import TokenResponse
from common.tools.utils.rest_api import execute_rest_request
import logging

logger = logging.getLogger(__name__)

_semaphore = asyncio.Semaphore(5)


async def get_outlook_credentials(user_id: str, connectorId: str | None = None) -> Optional[TokenResponse]:
    """Get Outlook credentials from token service."""
    try:
        user_data = await get_token().get_user_data(
            user_id=user_id,
            connector_name="outlook",
            connectorId=connectorId,
            needs_refresh=True,
        )
        return user_data
    except Exception as e:
        logger.error(f"Error getting Outlook credentials: {str(e)}")
        return None


async def execute_outlook_request(
    method: str, url: str, access_token: str, **kwargs: Any
) -> Any:
    """Execute a Microsoft Graph (Outlook) request; transient failures are retried (see ``rest_api``)."""
    headers = dict(kwargs.pop("headers", None) or {})
    headers["Authorization"] = f"Bearer {access_token}"
    headers["Content-Type"] = "application/json"
    return await execute_rest_request(
        method, url, api_name="Outlook", semaphore=_semaphore, headers=headers, **kwargs
    )


def parse_outlook_message(message: Dict[str, Any]):
    """Parse raw Outlook message into OutlookMessage object."""
    from .models import OutlookMessage

    sender = message.get("from", {}).get("emailAddress", {}).get("address", "")
    recipients = [r["emailAddress"]["address"] for r in message.get("toRecipients", [])]
    body = message.get("body", {}).get("content", "")
    attachments = message.get("attachments", [])
    return OutlookMessage(
        id=message["id"],
        subject=message.get("subject", ""),
        sender=sender,
        recipients=recipients,
        body=body,
        date=message.get("receivedDateTime", ""),
        is_read=message.get("isRead", False),
        importance=message.get("importance", "normal"),
        attachments=attachments if attachments else None,
    )
