"""Shared executor for google-api-python-client requests (Gmail, Calendar, Drive).

``HttpRequest.execute()`` is a blocking HTTP call, so it runs in a worker thread:
calling it directly on the event loop froze every other in-flight request (chat
streams included) for as long as Google took to answer.

Only failures that can succeed on a second try are retried: 429, 5xx, a 403 whose
reason is a rate limit, and network errors. A 400/401/403/404 is a final answer
and is raised at once instead of being sent three times with several seconds of
backoff in between.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httplib2
from googleapiclient.errors import HttpError
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
# Reasons Google puts on a 403 when the caller is rate limited, not forbidden.
RATE_LIMIT_REASONS = frozenset(
    {"rateLimitExceeded", "userRateLimitExceeded", "RATE_LIMIT_EXCEEDED"}
)
# Network failures (timeouts, resets, TLS, DNS) that are worth another attempt.
_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    httplib2.ServerNotFoundError,
)

# Read at call time so tests can swap in ``tenacity.wait_none()``.
_retry_wait = wait_exponential(multiplier=1, min=4, max=10)


class GoogleApiTransientError(Exception):
    """A Google API failure that may succeed if the same request is sent again."""


def is_rate_limited(error: HttpError) -> bool:
    """Return True if a Google API error body names a rate-limit reason."""
    try:
        payload = json.loads(error.content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    body = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(body, dict):
        return False
    for key in ("errors", "details"):
        items = body.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict) and item.get("reason") in RATE_LIMIT_REASONS:
                return True
    return False


async def _execute_once(
    request: Any, api_name: str, semaphore: asyncio.Semaphore
) -> Any:
    async with semaphore:
        try:
            response = await asyncio.to_thread(request.execute)
        except HttpError as e:
            status = e.resp.status if e.resp else None
            logger.error("%s API HttpError: status=%s, error=%s", api_name, status, e)
            if status in RETRYABLE_STATUSES or (status == 403 and is_rate_limited(e)):
                raise GoogleApiTransientError(
                    f"{api_name} API server/quota error: {status} - {e}"
                ) from e
            if status in (401, 403):
                raise ValueError(f"{api_name} credentials expired") from e
            raise Exception(f"{api_name} API error: {status} - {e}") from e
        except Exception as e:
            error_msg = (
                f"An unexpected error occurred with {api_name} API: "
                f"{type(e).__name__}: {e}"
            )
            logger.error(error_msg, exc_info=True)
            if isinstance(e, _TRANSPORT_ERRORS):
                raise GoogleApiTransientError(error_msg) from e
            raise Exception(error_msg) from e
    logger.debug("%s API response received. Type: %s", api_name, type(response))
    return response


async def execute_google_request(
    request: Any, *, api_name: str, semaphore: asyncio.Semaphore
) -> Any:
    """Run a google-api-python-client request in a worker thread.

    Args:
        request: An ``HttpRequest`` (anything with a blocking ``execute()``).
        api_name: Name used in log lines and error messages, e.g. ``"Gmail"``.
        semaphore: Caps concurrent requests to this API; held per attempt only,
            not while waiting to retry.

    Returns:
        The parsed response returned by ``request.execute()``.

    Raises:
        GoogleApiTransientError: 429, 5xx, rate-limited 403 or a network error
            that persisted for ``MAX_ATTEMPTS`` attempts.
        ValueError: 401, or a 403 that is not a rate limit (not retried).
        Exception: Any other failure, such as 400 or 404 (not retried).
    """
    retrying = AsyncRetrying(
        stop=stop_after_attempt(MAX_ATTEMPTS),
        wait=_retry_wait,
        retry=retry_if_exception_type(GoogleApiTransientError),
        reraise=True,
    )
    return await retrying(_execute_once, request, api_name, semaphore)
