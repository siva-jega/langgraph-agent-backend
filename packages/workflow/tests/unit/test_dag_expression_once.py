"""Expressions in node config are resolved once, by the DAG.

Values that arrive from outside the workflow (a webhook body, a form field, a
customer message) can contain "{{ ... }}" text. If an executor resolved its
already-resolved config again, that text would be expanded too and could pull
another step's output (an API key, a customer record) into a message or request
the sender controls. These tests run the real executors through DagExecutor.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from workflow_service.engine.dag import DagExecutor
from workflow_service.engine.nodes.connector import ConnectorStepExecutor
from workflow_service.engine.nodes.http_request import HttpRequestStepExecutor
from workflow_service.engine.nodes.identity_trigger import IdentityTriggerExecutor
from workflow_service.engine.nodes.send_message import SendMessageStepExecutor
from workflow_service.testing import FakeRunRepo, FakeWorkflowRepo

SECRET = "sk-live-SECRET"
# Text a sender can put in any field of the trigger payload.
INJECTED = "{{ $lookup-1.output.apiKey }}"


class _LookupExecutor:
    """Stands in for a step whose output must not leak (e.g. an internal API call)."""

    async def execute(self, config: dict, context: dict) -> dict:
        return {"apiKey": SECRET}


def _params(**values: object) -> list[dict]:
    return [{"key": k, "value": v} for k, v in values.items()]


async def _run(monkeypatch, action_type: str, action_params: list[dict], input_data: dict):
    """Run webhook-1 -> lookup-1 -> action-1 and return the run repo."""
    import workflow_service.engine.dag as dag_mod

    nodes = [
        {"nodeId": "webhook-1", "type": "WEBHOOK", "label": "Webhook"},
        {"nodeId": "lookup-1", "type": "LOOKUP", "label": "Lookup"},
        {"nodeId": "action-1", "type": action_type, "label": "Action", "inputParameters": action_params},
    ]
    edges = [
        {"sourceNodeId": "webhook-1", "targetNodeId": "lookup-1", "sourceHandle": None},
        {"sourceNodeId": "lookup-1", "targetNodeId": "action-1", "sourceHandle": None},
    ]
    run_repo = FakeRunRepo(run={"id": "run-1", "workflowId": "wf-1", "inputData": input_data})
    monkeypatch.setattr(dag_mod, "_run_repo", run_repo)
    monkeypatch.setattr(dag_mod, "_workflow_repo", FakeWorkflowRepo(nodes=nodes, edges=edges))
    monkeypatch.setattr(
        dag_mod,
        "STEP_EXECUTORS",
        {
            "WEBHOOK": IdentityTriggerExecutor,
            "LOOKUP": _LookupExecutor,
            "SEND_MESSAGE": SendMessageStepExecutor,
            "HTTP_REQUEST": HttpRequestStepExecutor,
            "CONNECTOR": ConnectorStepExecutor,
        },
    )
    await DagExecutor().execute("run-1")
    return run_repo


async def test_email_does_not_expand_templates_inside_trigger_data(monkeypatch, fake_email) -> None:
    run_repo = await _run(
        monkeypatch,
        "SEND_MESSAGE",
        _params(
            channel="GMAIL",
            to="{{ $webhook-1.output.email }}",
            subject="Re: {{ $webhook-1.output.topic }}",
            message="Thanks! You wrote: {{ $webhook-1.output.message }}",
        ),
        {"email": "sender@example.com", "topic": INJECTED, "message": INJECTED},
    )

    assert run_repo.final_step_status("action-1") == "COMPLETED"
    assert fake_email == [
        {
            "to": "sender@example.com",
            "subject": f"Re: {INJECTED}",
            "body": f"Thanks! You wrote: {INJECTED}",
        }
    ]


async def test_widget_message_does_not_expand_templates_inside_trigger_data(
    monkeypatch, respx_mock
) -> None:
    route = respx_mock.post("http://nestjs-test/internal/widget/send-message").mock(
        return_value=httpx.Response(200, json={"chatId": "c1"})
    )
    await _run(
        monkeypatch,
        "SEND_MESSAGE",
        _params(
            channel="WIDGET",
            message="We got your note: {{ $webhook-1.output.note }}",
            cartUrl="{{ $webhook-1.output.cart }}",
        ),
        {"sessionId": "sess-1", "note": INJECTED, "cart": INJECTED},
    )

    sent = route.calls.last.request
    assert SECRET.encode() not in sent.content
    assert INJECTED.encode() in sent.content


async def test_http_request_does_not_expand_templates_inside_trigger_data(
    monkeypatch, respx_mock
) -> None:
    route = respx_mock.route(host="api.example.com", path="/notes").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    await _run(
        monkeypatch,
        "HTTP_REQUEST",
        _params(
            method="POST",
            url="https://api.example.com/notes?q={{ $webhook-1.output.q }}",
            headers={"X-Note": "{{ $webhook-1.output.q }}"},
            bodyTemplate="note={{ $webhook-1.output.q }}",
        ),
        {"q": INJECTED},
    )

    sent = route.calls.last.request
    assert SECRET not in str(sent.url)
    assert sent.headers["x-note"] == INJECTED
    assert sent.content == f"note={INJECTED}".encode()


async def test_connector_does_not_expand_templates_inside_trigger_data(monkeypatch) -> None:
    tool = MagicMock()
    tool.ainvoke = AsyncMock(return_value={"ok": True})
    registry = MagicMock()
    registry.get_tool_by_name.return_value = tool
    monkeypatch.setattr("workflow_service.engine.nodes.connector.registry", registry)
    monkeypatch.setattr(
        "workflow_service.engine.nodes.connector._fetch_workspace_apps",
        AsyncMock(return_value=[]),
    )

    await _run(
        monkeypatch,
        "CONNECTOR",
        _params(
            provider="slack",
            action="send_message",
            params={"text": "New ticket: {{ $webhook-1.output.message }}"},
        ),
        {"message": INJECTED},
    )

    tool_params = tool.ainvoke.call_args[0][0]
    assert tool_params == {"text": f"New ticket: {INJECTED}"}


@pytest.mark.parametrize("value", [f"Bearer {INJECTED}", INJECTED])
async def test_expressions_written_in_the_node_still_resolve(monkeypatch, respx_mock, value) -> None:
    """The workflow author's own expressions are resolved as before."""
    route = respx_mock.get("https://api.example.com/me").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    await _run(
        monkeypatch,
        "HTTP_REQUEST",
        _params(method="GET", url="https://api.example.com/me", headers={"Authorization": value}),
        {},
    )

    assert route.calls.last.request.headers["authorization"] == value.replace(INJECTED, SECRET)
