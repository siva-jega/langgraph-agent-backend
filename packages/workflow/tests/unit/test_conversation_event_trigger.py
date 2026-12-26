"""'Message Received' (CONVERSATION_EVENT) triggers: filters left empty match every event."""

from __future__ import annotations

import json

import pytest

from workflow_service.events import subscriber
from workflow_service.events.trigger_evaluator import TriggerFilterEvaluator

EVENT = {
    "workspaceId": "ws-1",
    "conversationId": "conv-1",
    "agentId": "agent-1",
    "channel": "WHATSAPP",
}

evaluator = TriggerFilterEvaluator()


# ---------------------------------------------------------------------------
# TriggerFilterEvaluator
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("filter_json", [None, {}])
def test_no_filter_matches(filter_json):
    assert evaluator.evaluate(filter_json, EVENT) is True


@pytest.mark.parametrize("empty", ["", "   ", None])
def test_empty_filters_match_all_events(empty):
    filter_json = {"agentId": empty, "channel": empty}

    assert evaluator.evaluate(filter_json, EVENT) is True
    assert evaluator.evaluate(filter_json, {**EVENT, "agentId": "agent-2", "channel": "GMAIL"}) is True


def test_empty_agent_still_applies_channel_filter():
    filter_json = {"agentId": "", "channel": "instagram"}

    assert evaluator.evaluate(filter_json, {**EVENT, "channel": "INSTAGRAM"}) is True
    assert evaluator.evaluate(filter_json, EVENT) is False


def test_agent_filter_matches_only_that_agent():
    filter_json = {"agentId": "agent-1"}

    assert evaluator.evaluate(filter_json, EVENT) is True
    assert evaluator.evaluate(filter_json, {**EVENT, "agentId": "agent-2"}) is False
    assert evaluator.evaluate(filter_json, {**EVENT, "agentId": None}) is False


def test_agent_filter_compares_ids_as_text():
    assert evaluator.evaluate({"agentId": "42"}, {**EVENT, "agentId": 42}) is True
    assert evaluator.evaluate({"agentId": " agent-1 "}, EVENT) is True


def test_channel_filter_ignores_case_and_surrounding_space():
    assert evaluator.evaluate({"channel": " whatsapp "}, EVENT) is True
    assert evaluator.evaluate({"channel": "gmail"}, EVENT) is False


def test_channel_filter_rejects_event_without_channel():
    assert evaluator.evaluate({"channel": "whatsapp"}, {**EVENT, "channel": None}) is False
    assert evaluator.evaluate({"channel": "whatsapp"}, {"workspaceId": "ws-1"}) is False


# ---------------------------------------------------------------------------
# Subscriber: inputParameters saved by the editor -> runs enqueued
# ---------------------------------------------------------------------------


class FakeNodeRepo:
    def __init__(self, nodes: list[dict]):
        self.nodes = nodes

    async def get_all_active_conversation_event_triggers(self) -> list[dict]:
        return self.nodes


class FakeRunRepo:
    def __init__(self):
        self.created: list[dict] = []

    async def create(self, **kwargs) -> dict:
        self.created.append(kwargs)
        return {"id": f"run-{len(self.created)}"}


def _node(node_id: str, params, workspace_id: str = "ws-1") -> dict:
    return {
        "id": node_id,
        "workflowId": f"wf-{node_id}",
        "workspaceId": workspace_id,
        "inputParameters": params,
    }


@pytest.fixture
def wiring(monkeypatch):
    runs = FakeRunRepo()
    enqueued: list[tuple[str, str]] = []

    async def _fake_enqueue(run_id: str, workflow_id: str) -> None:
        enqueued.append((run_id, workflow_id))

    def _install(nodes: list[dict]):
        monkeypatch.setattr(subscriber, "_node_repo", FakeNodeRepo(nodes))
        monkeypatch.setattr(subscriber, "_run_repo", runs)
        monkeypatch.setattr(subscriber, "enqueue_run", _fake_enqueue)
        return runs, enqueued

    return _install


async def test_trigger_with_empty_fields_fires_for_any_agent_and_channel(wiring):
    runs, enqueued = wiring([
        _node("blank", [{"key": "agentId", "value": ""}, {"key": "channel", "value": None}]),
    ])

    await subscriber._handle_conversation_event(EVENT)

    assert [r["trigger_node_id"] for r in runs.created] == ["blank"]
    assert runs.created[0]["input_data"] == EVENT
    assert runs.created[0]["correlation_id"] == "conv-1"
    assert enqueued == [("run-1", "wf-blank")]


async def test_null_channel_does_not_stop_other_triggers(wiring):
    runs, enqueued = wiring([
        _node("null-channel", json.dumps([{"key": "channel", "value": None}])),
        _node("scoped", [{"key": "agentId", "value": "agent-1"}, {"key": "channel", "value": "whatsapp"}]),
    ])

    await subscriber._handle_conversation_event(EVENT)

    assert [r["trigger_node_id"] for r in runs.created] == ["null-channel", "scoped"]
    assert [wf for _, wf in enqueued] == ["wf-null-channel", "wf-scoped"]


async def test_non_matching_triggers_are_skipped(wiring):
    runs, enqueued = wiring([
        _node("other-agent", [{"key": "agentId", "value": "agent-2"}]),
        _node("other-channel", [{"key": "channel", "value": "gmail"}]),
        _node("other-workspace", [], workspace_id="ws-2"),
    ])

    await subscriber._handle_conversation_event(EVENT)

    assert runs.created == []
    assert enqueued == []
