"""Publish workflow runs to the SQS queue that ``engine.worker`` consumes."""

import json
from urllib.parse import urlparse

import aioboto3

from workflow_service.core.config import app_settings


class QueueNotConfiguredError(RuntimeError):
    """Raised when WORKFLOW_QUEUE_URL is missing, so runs cannot be queued."""


def sqs_endpoint_url(queue_url: str) -> str | None:
    """Return a custom endpoint for local SQS emulators (http://...), else None for AWS."""
    parsed = urlparse(queue_url)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme == "http" else None


async def enqueue_run(run_id: str, workflow_id: str) -> None:
    """Send a run to the workflow queue. Raises on any failure so callers can mark the run FAILED."""
    queue_url = app_settings.WORKFLOW_QUEUE_URL
    if not queue_url:
        raise QueueNotConfiguredError("WORKFLOW_QUEUE_URL is not set")
    session = aioboto3.Session()
    async with session.client(
        "sqs", region_name=app_settings.AWS_REGION, endpoint_url=sqs_endpoint_url(queue_url)
    ) as sqs:
        await sqs.send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps({"workflowRunId": run_id, "workflowId": workflow_id}),
        )
