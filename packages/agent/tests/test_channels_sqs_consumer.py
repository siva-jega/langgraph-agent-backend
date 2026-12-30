"""Channels SQS consumer: a bad message must never stop a worker.

Workers are never restarted, and an undeleted message is redelivered to the
next worker, so one message that crashes a worker can take down the whole pool.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.modules.channels import service as channels_service
from app.modules.channels.consumers import sqs_consumer


class _FakeSQS:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def delete_message(self, QueueUrl: str, ReceiptHandle: str) -> None:
        self.deleted.append(ReceiptHandle)


def _msg(body: str, receipt: str = "rh-1", msg_id: str = "m-1") -> dict:
    return {"MessageId": msg_id, "Body": body, "ReceiptHandle": receipt}


@pytest.fixture
def processed(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Record payloads handed to process_inbound_message instead of running it."""
    seen: list[dict] = []

    async def _fake_process(raw: dict) -> None:
        seen.append(raw)

    monkeypatch.setattr(channels_service, "process_inbound_message", _fake_process)
    return seen


async def test_valid_message_is_processed_and_deleted(processed: list[dict]) -> None:
    sqs = _FakeSQS()
    payload = {"channel": "whatsapp", "source": "meta", "text": "hi"}

    await sqs_consumer._process_one(sqs, "q", _msg(json.dumps(payload)))

    assert processed == [payload]
    assert sqs.deleted == ["rh-1"]


@pytest.mark.parametrize("body", ["[]", "[1, 2]", "null", '"hello"', "42", "true"])
async def test_non_object_json_body_is_skipped_without_raising(
    processed: list[dict], body: str
) -> None:
    sqs = _FakeSQS()

    await sqs_consumer._process_one(sqs, "q", _msg(body))

    assert processed == []
    # Same as an unparseable body: left for SQS redelivery / dead-letter queue.
    assert sqs.deleted == []


async def test_invalid_json_body_is_skipped_without_raising(processed: list[dict]) -> None:
    sqs = _FakeSQS()

    await sqs_consumer._process_one(sqs, "q", _msg("{not json"))

    assert processed == []
    assert sqs.deleted == []


async def _run_worker_until_drained(sqs: _FakeSQS, messages: list[dict]) -> asyncio.Task:
    queue: asyncio.Queue = asyncio.Queue()
    for m in messages:
        queue.put_nowait(m)
    worker = asyncio.create_task(sqs_consumer._worker_loop(1, sqs, queue))
    await asyncio.wait_for(queue.join(), timeout=2)
    return worker


async def _stop(worker: asyncio.Task) -> None:
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)


async def test_worker_keeps_consuming_after_non_object_body(processed: list[dict]) -> None:
    sqs = _FakeSQS()
    good = {"channel": "instagram", "text": "still here?"}

    worker = await _run_worker_until_drained(
        sqs,
        [_msg("[]", receipt="rh-bad", msg_id="bad"), _msg(json.dumps(good), receipt="rh-good")],
    )
    try:
        assert not worker.done(), "worker exited after a non-object message body"
        assert processed == [good]
        assert sqs.deleted == ["rh-good"]
    finally:
        await _stop(worker)


async def test_worker_survives_unexpected_error_from_process_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def _flaky(sqs_client, queue_url: str, msg: dict) -> None:
        calls.append(msg["MessageId"])
        if msg["MessageId"] == "boom":
            raise RuntimeError("unexpected")

    monkeypatch.setattr(sqs_consumer, "_process_one", _flaky)

    worker = await _run_worker_until_drained(
        _FakeSQS(), [_msg("{}", msg_id="boom"), _msg("{}", msg_id="after")]
    )
    try:
        assert not worker.done()
        assert calls == ["boom", "after"]
    finally:
        await _stop(worker)


async def test_worker_still_stops_on_cancel(processed: list[dict]) -> None:
    worker = asyncio.create_task(sqs_consumer._worker_loop(1, _FakeSQS(), asyncio.Queue()))
    await asyncio.sleep(0)

    worker.cancel()
    results = await asyncio.gather(worker, return_exceptions=True)

    assert isinstance(results[0], asyncio.CancelledError)
