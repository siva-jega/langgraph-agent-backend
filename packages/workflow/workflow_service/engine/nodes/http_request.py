import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class HttpStepError(Exception):
    def __init__(self, status_code: int, body: Any):
        self.status_code = status_code
        self.body = body
        super().__init__(f"HTTP {status_code}")


class HttpRequestStepExecutor:
    async def execute(
        self, config: dict[str, Any], context: dict[str, Any]
    ) -> dict[str, Any]:
        # The DAG has already resolved {{ }} expressions in config (see DagExecutor).
        method = config.get("method", "GET").upper()
        url = config.get("url", "")
        headers = config.get("headers") or {}
        timeout_ms = config.get("timeoutMs", 10000)
        timeout_s = timeout_ms / 1000

        body = config.get("bodyTemplate") or None

        logger.info("HTTP_REQUEST: %s %s", method, url)

        async with httpx.AsyncClient(timeout=timeout_s) as client:
            if isinstance(body, dict):
                response = await client.request(method, url, headers=headers, json=body)
            elif body:
                response = await client.request(method, url, headers=headers, content=str(body))
            else:
                response = await client.request(method, url, headers=headers)

        # Parse response body
        try:
            response_body = response.json()
        except Exception:
            response_body = response.text

        if response.status_code >= 400:
            raise HttpStepError(response.status_code, response_body)

        return response_body if isinstance(response_body, dict) else {"body": response_body}
