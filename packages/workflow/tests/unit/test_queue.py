"""The publisher must send runs to the same SQS queue the worker polls."""

import json

import pytest

from workflow_service.engine import queue


class FakeSQS:
    def __init__(self, sent):
        self.sent = sent

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)


class FakeSession:
    calls = []
    sent = []

    def client(self, service_name, **kwargs):
        FakeSession.calls.append((service_name, kwargs))
        return FakeSQS(FakeSession.sent)


@pytest.fixture(autouse=True)
def fake_session(monkeypatch):
    FakeSession.calls, FakeSession.sent = [], []
    monkeypatch.setattr(queue.aioboto3, "Session", FakeSession)


@pytest.mark.asyncio
async def test_enqueue_sends_run_to_the_worker_queue(monkeypatch):
    monkeypatch.setattr(queue.app_settings, "WORKFLOW_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/123/workflows")

    await queue.enqueue_run("run-1", "wf-1")

    assert FakeSession.calls[0][0] == "sqs"
    assert FakeSession.calls[0][1]["endpoint_url"] is None
    message = FakeSession.sent[0]
    assert message["QueueUrl"].endswith("/workflows")
    assert json.loads(message["MessageBody"]) == {"workflowRunId": "run-1", "workflowId": "wf-1"}


@pytest.mark.asyncio
async def test_local_emulator_url_sets_custom_endpoint(monkeypatch):
    monkeypatch.setattr(queue.app_settings, "WORKFLOW_QUEUE_URL", "http://localhost:9324/000000000000/workflows")

    await queue.enqueue_run("run-2", "wf-1")

    assert FakeSession.calls[0][1]["endpoint_url"] == "http://localhost:9324"


@pytest.mark.asyncio
async def test_missing_queue_url_raises(monkeypatch):
    monkeypatch.setattr(queue.app_settings, "WORKFLOW_QUEUE_URL", None)

    with pytest.raises(queue.QueueNotConfiguredError):
        await queue.enqueue_run("run-3", "wf-1")
    assert FakeSession.sent == []
