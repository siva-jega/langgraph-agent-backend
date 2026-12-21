"""Repositories decode jsonb columns, which asyncpg returns as JSON text."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from common.infrastructure.postgres import clear_pg, set_pg
from workflow_service.db.rows import decode_json, row_to_dict
from workflow_service.modules.runs import service as runs_service
from workflow_service.modules.triggers import service as triggers_service
from workflow_service.modules.triggers.models import TriggerCreate
from workflow_service.modules.workflows import service as workflows_service

NOW = datetime(2026, 1, 1)
ORDER = {"orderId": "1001"}

WORKFLOW = {
    "id": "wf-1",
    "workspaceId": "ws-1",
    "name": "Order follow-up",
    "description": None,
    "status": "ACTIVE",
    "version": 1,
    "createdAt": NOW,
    "updatedAt": NOW,
}
NODE = {
    "id": "n-1",
    "nodeId": "start",
    "type": "MANUAL",
    "category": "TRIGGER",
    "label": "Start",
    "config": '{"color": "blue"}',
    "inputParameters": '[{"key": "a", "value": 1}]',
    "outputParameters": "[]",
    "positionX": 0.0,
    "positionY": 0.0,
    "errorPolicy": "FAIL",
    "createdAt": NOW,
}
RUN = {
    "id": "run-1",
    "workflowId": "wf-1",
    "triggerNodeId": None,
    "status": "FAILED",
    "correlationId": None,
    "inputData": json.dumps(ORDER),
    "errorMessage": None,
    "startedAt": None,
    "completedAt": None,
    "createdAt": NOW,
}
RUN_NODE = {
    "id": "rn-1",
    "nodeId": "start",
    "status": "COMPLETED",
    "inputData": json.dumps(ORDER),
    "outputData": '{"ok": true}',
    "errorMessage": None,
    "retryCount": 0,
    "startedAt": None,
    "completedAt": None,
}
TRIGGER = {
    "id": "t-1",
    "workflowDefinitionId": "wf-1",
    "type": "WEBHOOK",
    "configJson": '{"path": "/orders"}',
    "webhookUrl": None,
    "agentId": None,
    "filterJson": '{"channel": "whatsapp"}',
    "isActive": True,
    "createdAt": NOW,
}


class FakeConn:
    """Answers each query with the rows of the first table name it mentions."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict]] = {
            '"Workflows"': [WORKFLOW],
            '"WorkflowNodes"': [NODE],
            '"WorkflowEdges"': [],
            '"WorkflowRuns"': [RUN],
            '"WorkflowNodeRuns"': [RUN_NODE],
            '"WorkflowTrigger"': [TRIGGER],
        }
        self.inserts: list[tuple] = []

    async def fetch(self, query: str, *args) -> list[dict]:
        if "INSERT" in query:
            self.inserts.append(args)
        return next(rows for table, rows in self.tables.items() if table in query)

    async def fetchrow(self, query: str, *args) -> dict | None:
        return next(iter(await self.fetch(query, *args)), None)

    async def fetchval(self, query: str, *args) -> int:
        return len(await self.fetch(query, *args))


@pytest.fixture
def conn():
    fake = FakeConn()

    class FakePg:
        @asynccontextmanager
        async def acquire(self):
            yield fake

    set_pg(FakePg())
    yield fake
    clear_pg()


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ('{"a": [1, 2]}', {"a": [1, 2]}),
        ("[]", []),
        ({"a": 1}, {"a": 1}),
        (None, None),
        (json.dumps(json.dumps(ORDER)), ORDER),
        ("not json", "not json"),
    ],
)
def test_decode_json(stored, expected):
    assert decode_json(stored) == expected


def test_row_to_dict_only_decodes_the_named_columns():
    row = {"id": "1", "correlationId": "42", "inputData": "{}"}

    assert row_to_dict(row, ("inputData", "absent")) == {"id": "1", "correlationId": "42", "inputData": {}}


async def test_get_workflow_decodes_node_columns(conn):
    node = (await workflows_service.get_workflow("wf-1", "ws-1")).nodes[0]

    assert node.config == {"color": "blue"}
    assert node.inputParameters == [{"key": "a", "value": 1}]
    assert node.outputParameters == []


async def test_list_and_get_run_decode_input_and_output(conn):
    listed = await runs_service.list_runs("wf-1", "ws-1")
    detail = await runs_service.get_run("wf-1", "ws-1", "run-1")

    assert listed.data[0]["inputData"] == ORDER
    assert detail.inputData == ORDER
    assert detail.nodes[0].inputData == ORDER
    assert detail.nodes[0].outputData == {"ok": True}


async def test_runs_retried_before_the_fix_are_still_readable(conn):
    conn.tables['"WorkflowRuns"'] = [{**RUN, "inputData": json.dumps(json.dumps(ORDER))}]

    assert (await runs_service.list_runs("wf-1", "ws-1")).data[0]["inputData"] == ORDER


async def test_retry_stores_the_input_as_an_object(conn, monkeypatch):
    monkeypatch.setattr(runs_service, "enqueue_run", AsyncMock())

    await runs_service.retry_run("wf-1", "ws-1", "run-1")

    _id, _workflow_id, _trigger_node_id, input_data, _correlation_id = conn.inserts[0]
    assert json.loads(input_data) == ORDER


async def test_triggers_decode_config_and_filter(conn):
    created = await triggers_service.create_trigger("wf-1", "ws-1", TriggerCreate(type="WEBHOOK"))
    listed = await triggers_service.list_triggers("wf-1", "ws-1")

    for trigger in (created, *listed):
        assert trigger.configJson == {"path": "/orders"}
        assert trigger.filterJson == {"channel": "whatsapp"}
