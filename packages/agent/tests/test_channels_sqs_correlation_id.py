"""Channels SQS consumer: each inbound message is logged under its own correlation id.

Workers are long-lived tasks that inherit the consumer's context, and
``get_correlation_id()`` caches the first id it resolves in a ContextVar, so a
correlation id must be scoped to one message or it leaks into the next ones.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from app.modules.channels import service as channels_service
from app.modules.channels.consumers import sqs_consumer
from common.otel_utils import TraceIdFilter, _correlation_id_ctx, get_correlation_id, traced

UPSTREAM_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
UPSTREAM_TRACEPARENT = f"00-{UPSTREAM_TRACE_ID}-00f067aa0ba902b7-01"


class _FakeSQS:
    async def delete_message(self, QueueUrl: str, ReceiptHandle: str) -> None:
        pass


def _msg(payload: dict, n: int = 1) -> dict:
    return {"MessageId": f"m-{n}", "Body": json.dumps(payload), "ReceiptHandle": f"rh-{n}"}


@pytest.fixture(autouse=True)
def recording_tracer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use a real (local, non-exporting) tracer so spans carry trace ids."""
    monkeypatch.setattr(sqs_consumer, "_tracer", TracerProvider().get_tracer("test"))


@pytest.fixture
def seen_ids(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Record the correlation id in effect while each message is processed."""
    seen: dict[str, str] = {}

    async def _fake_process(raw: dict) -> None:
        seen[raw["name"]] = get_correlation_id()

    monkeypatch.setattr(channels_service, "process_inbound_message", _fake_process)
    return seen


async def test_each_message_in_a_worker_gets_its_own_correlation_id(
    seen_ids: dict[str, str],
) -> None:
    # The consumer logs at startup before creating workers, which caches an id
    # in the context every worker task copies.
    startup_id = get_correlation_id()

    queue: asyncio.Queue = asyncio.Queue()
    for n, payload in enumerate(
        [
            {"name": "explicit", "traceId": "trace-from-producer"},
            {"name": "plain-1"},
            {"name": "w3c", "traceparent": UPSTREAM_TRACEPARENT},
            {"name": "plain-2"},
        ]
    ):
        queue.put_nowait(_msg(payload, n))

    worker = asyncio.create_task(sqs_consumer._worker_loop(1, _FakeSQS(), queue))
    try:
        await asyncio.wait_for(queue.join(), timeout=2)
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    assert seen_ids["explicit"] == "trace-from-producer"
    # A propagated W3C context wins over anything left by an earlier message.
    assert seen_ids["w3c"] == UPSTREAM_TRACE_ID
    plain_ids = [seen_ids["plain-1"], seen_ids["plain-2"]]
    assert all(plain_ids)
    assert len({startup_id, "trace-from-producer", UPSTREAM_TRACE_ID, *plain_ids}) == 5


async def test_auto_traced_worker_still_gives_each_message_its_own_id(
    monkeypatch: pytest.MonkeyPatch, seen_ids: dict[str, str]
) -> None:
    # With OpenTelemetry enabled (the default), app startup wraps every function
    # in the app package with ``traced``. The wrapper resolves the correlation id
    # under the long-lived worker span before the per-message span exists.
    provider = TracerProvider()
    monkeypatch.setattr(sqs_consumer, "_tracer", provider.get_tracer("test"))
    monkeypatch.setattr(trace, "get_tracer", lambda *a, **k: provider.get_tracer("auto"))
    # Wrap every function defined in the module, as auto_trace_module_functions does.
    for name, obj in list(vars(sqs_consumer).items()):
        if inspect.isfunction(obj) and obj.__module__ == sqs_consumer.__name__:
            monkeypatch.setattr(sqs_consumer, name, traced(obj))

    queue: asyncio.Queue = asyncio.Queue()
    for n, payload in enumerate(
        [
            {"name": "plain-1"},
            {"name": "explicit", "traceId": "trace-from-producer"},
            {"name": "w3c", "traceparent": UPSTREAM_TRACEPARENT},
            {"name": "plain-2"},
        ]
    ):
        queue.put_nowait(_msg(payload, n))

    worker = asyncio.create_task(sqs_consumer._worker_loop(1, _FakeSQS(), queue))
    try:
        await asyncio.wait_for(queue.join(), timeout=2)
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    assert seen_ids["explicit"] == "trace-from-producer"
    assert seen_ids["w3c"] == UPSTREAM_TRACE_ID
    assert len(set(seen_ids.values())) == 4


async def test_correlation_id_is_restored_after_the_message(
    seen_ids: dict[str, str],
) -> None:
    token = _correlation_id_ctx.set("worker-context")
    try:
        await sqs_consumer._process_one(
            _FakeSQS(), "q", _msg({"name": "m", "traceId": "per-message"})
        )
        assert seen_ids["m"] == "per-message"
        assert _correlation_id_ctx.get() == "worker-context"
    finally:
        _correlation_id_ctx.reset(token)


async def test_non_string_trace_id_is_not_used_as_correlation_id(
    seen_ids: dict[str, str],
) -> None:
    await sqs_consumer._process_one(_FakeSQS(), "q", _msg({"name": "m", "traceId": 12345}))

    assert isinstance(seen_ids["m"], str)
    assert seen_ids["m"] and seen_ids["m"] != "12345"


async def test_failure_log_carries_the_failing_messages_correlation_id(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def _boom(raw: dict) -> None:
        raise RuntimeError("downstream failed")

    monkeypatch.setattr(channels_service, "process_inbound_message", _boom)
    caplog.handler.addFilter(TraceIdFilter())
    worker_id = get_correlation_id()  # cached at worker level, as the startup log line does

    with caplog.at_level(logging.ERROR, logger=sqs_consumer.__name__):
        await sqs_consumer._process_one(_FakeSQS(), "q", _msg({"traceId": "first-msg"}, 1))
        await sqs_consumer._process_one(_FakeSQS(), "q", _msg({"channel": "whatsapp"}, 2))

    failures = [r for r in caplog.records if "Failed to process SQS message" in r.getMessage()]
    assert len(failures) == 2
    assert failures[0].correlation_id == "first-msg"
    # The second message has no traceId: it must not be logged under the first
    # message's id or the worker's cached id.
    assert failures[1].correlation_id not in ("first-msg", worker_id, "")
