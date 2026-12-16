"""Shared executor for ``requests`` calls to JSON REST APIs (Slack, Notion, Outlook).

``requests`` blocks, so each call runs in a worker thread. It also waits forever
unless given a timeout, and a request that never got an answer used to hold one
of the provider's semaphore slots (and a worker thread) for good. Every call now
gets ``DEFAULT_TIMEOUT`` unless the caller passes its own.

Only failures that can succeed on a second try are retried: 429, 5xx and network
errors (refused or reset connections, timeouts). A 400/401/403/404 is a final
answer and is raised at once, instead of being sent up to nine times with
several seconds of backoff in between.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping

import requests
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
# (connect, read) timeout in seconds.
DEFAULT_TIMEOUT: tuple[float, float] = (10.0, 30.0)

# Read at call time so tests can swap in ``tenacity.wait_none()``.
_retry_wait = wait_exponential(multiplier=1, min=4, max=10)


class RestApiError(Exception):
    """A REST API request failed and sending it again will not help."""


class RestApiTransientError(RestApiError):
    """A REST API failure that may succeed if the same request is sent again."""


async def _request_once(
    method: str,
    url: str,
    api_name: str,
    semaphore: asyncio.Semaphore,
    headers: dict[str, str],
    kwargs: dict[str, Any],
) -> Any:
    async with semaphore:
        try:
            response = await asyncio.to_thread(
                requests.request, method, url, headers=headers, **kwargs
            )
        except (requests.ConnectionError, requests.Timeout) as e:
            logger.warning("%s API network error for %s %s: %s", api_name, method, url, e)
            raise RestApiTransientError(f"{api_name} API error: {e}") from e
        except requests.RequestException as e:
            raise RestApiError(f"{api_name} API error: {e}") from e

    try:
        response.raise_for_status()
    except requests.HTTPError as e:
        status = response.status_code
        logger.error("%s API HTTP %s for %s %s", api_name, status, method, url)
        if status in RETRYABLE_STATUSES:
            raise RestApiTransientError(f"{api_name} API error: {e}") from e
        raise RestApiError(f"{api_name} API error: {e}") from e

    try:
        return response.json()
    except ValueError as e:
        raise RestApiError(f"{api_name} API error: response was not valid JSON") from e


async def execute_rest_request(
    method: str,
    url: str,
    *,
    api_name: str,
    semaphore: asyncio.Semaphore,
    headers: Mapping[str, str] | None = None,
    **kwargs: Any,
) -> Any:
    """Send a JSON REST API request in a worker thread and return the parsed body.

    Args:
        method: HTTP method, e.g. ``"GET"``.
        url: Full request URL.
        api_name: Name used in log lines and error messages, e.g. ``"Slack"``.
        semaphore: Caps concurrent requests to this API; held per attempt only,
            not while waiting to retry.
        headers: Request headers, sent unchanged on every attempt.
        **kwargs: Passed to ``requests.request`` (``params``, ``json``, ...).
            ``timeout`` defaults to ``DEFAULT_TIMEOUT``.

    Returns:
        The JSON-decoded response body.

    Raises:
        RestApiTransientError: 429, 5xx or a network error that persisted for
            ``MAX_ATTEMPTS`` attempts.
        RestApiError: Any other HTTP error status, such as 400, 401, 403 or 404,
            or a body that is not JSON (not retried).
    """
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    retrying = AsyncRetrying(
        stop=stop_after_attempt(MAX_ATTEMPTS),
        wait=_retry_wait,
        retry=retry_if_exception_type(RestApiTransientError),
        reraise=True,
    )
    return await retrying(
        _request_once, method, url, api_name, semaphore, dict(headers or {}), kwargs
    )
