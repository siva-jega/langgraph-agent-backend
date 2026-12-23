"""Tests for wait-node pause/resume flow in DagExecutor."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from workflow_service.engine.dag import DagExecutor
from workflow_service.engine.nodes.wait import PauseRequired
from workflow_service.testing import FakeRunRepo, FakeWorkflowRepo


def make_node(
    node_id: str,
    node_type: str = "WEBHOOK",
    params: list | None = None,
    error_policy: str = "FAIL",
) -> dict:
    return {
        "nodeId": node_id,
        "type": node_type,
        "label": node_id,
        "inputParameters": params or [],
        "errorPolicy": error_policy,
    }


def make_edge(src: str, tgt: str, handle: str | None = None) -> dict:
    return {"sourceNodeId": src, "targetNodeId": tgt, "sourceHandle": handle}


class _OkExecutor:
    async def execute(self, config, context):
        return {"ok": True}


class _LongWaitExecutor:
    async def execute(self, config, context):
        raise PauseRequired(resume_at=datetime.now(timezone.utc) + timedelta(hours=1))


def _setup(monkeypatch, run_repo, workflow_repo, executors):
    import workflow_service.engine.dag as dag_mod
    monkeypatch.setattr(dag_mod, "_run_repo", run_repo)
    monkeypatch.setattr(dag_mod, "_workflow_repo", workflow_repo)
    monkeypatch.setattr(dag_mod, "STEP_EXECUTORS", executors)
    return DagExecutor()


async def test_wait_node_pauses_run_and_schedules_temporal(monkeypatch):
    nodes = [make_node("trigger"), make_node("wait", "WAIT"), make_node("action")]
    edges = [make_edge("trigger", "wait"), make_edge("wait", "action")]

    run_repo = FakeRunRepo(run={"id": "run-1", "workflowId": "wf-1", "status": "PENDING", "inputData": {}})
    workflow_repo = FakeWorkflowRepo(nodes=nodes, edges=edges)

    mock_schedule = AsyncMock()
    monkeypatch.setattr("workflow_service.engine.dag._schedule_resume", mock_schedule)

    executor = _setup(monkeypatch, run_repo, workflow_repo, {
        "WEBHOOK": _OkExecutor,
        "WAIT": _LongWaitExecutor,
        "ACT": _OkExecutor,
    })

    await executor.execute("run-1")

    assert "PAUSED" in run_repo.status_history
    assert mock_schedule.called
    assert "action" not in run_repo._nodes_created


async def test_wait_node_resume_completes_wait_and_continues(monkeypatch):
    nodes = [make_node("trigger"), make_node("wait", "WAIT"), make_node("action")]
    edges = [make_edge("trigger", "wait"), make_edge("wait", "action")]

    preloaded = [
        {"id": "step-trigger", "nodeId": "trigger", "status": "COMPLETED", "outputData": {"ok": True}},
        {"id": "step-wait", "nodeId": "wait", "status": "RUNNING", "outputData": None},
    ]
    run_repo = FakeRunRepo(
        run={"id": "run-1", "workflowId": "wf-1", "status": "PAUSED", "inputData": {}},
        preloaded_steps=preloaded,
    )
    workflow_repo = FakeWorkflowRepo(nodes=nodes, edges=edges)

    executor = _setup(monkeypatch, run_repo, workflow_repo, {
        "WEBHOOK": _OkExecutor,
        "WAIT": _LongWaitExecutor,
        "ACT": _OkExecutor,
    })

    await executor.execute("run-1")

    assert run_repo.status_history[-1] == "COMPLETED"
    assert run_repo.final_step_status("wait") == "COMPLETED"
    assert "action" in run_repo._nodes_created
    assert run_repo.final_step_status("action") == "COMPLETED"


async def test_wait_node_resume_does_not_re_pause(monkeypatch):
    nodes = [make_node("wait", "WAIT")]
    edges = []

    preloaded = [
        {"id": "step-wait", "nodeId": "wait", "status": "RUNNING", "outputData": None},
    ]
    run_repo = FakeRunRepo(
        run={"id": "run-1", "workflowId": "wf-1", "status": "PAUSED", "inputData": {}},
        preloaded_steps=preloaded,
    )
    workflow_repo = FakeWorkflowRepo(nodes=nodes, edges=edges)

    mock_schedule = AsyncMock()
    monkeypatch.setattr("workflow_service.engine.dag._schedule_resume", mock_schedule)

    executor = _setup(monkeypatch, run_repo, workflow_repo, {"WAIT": _LongWaitExecutor})

    await executor.execute("run-1")

    assert not mock_schedule.called
    assert run_repo.status_history[-1] == "COMPLETED"
    assert run_repo.final_step_status("wait") == "COMPLETED"


def _saved_steps(run_repo: FakeRunRepo) -> list[dict]:
    """The rows a resumed run would load, as left behind by the paused one."""
    return [
        {
            "id": f"saved-{node_id}",
            "nodeId": node_id,
            "status": run_repo.final_step_status(node_id),
            "outputData": run_repo.step_output(node_id),
        }
        for node_id in run_repo._nodes_created
    ]


async def _pause_then_resume(monkeypatch, nodes, edges, executors) -> tuple[FakeRunRepo, FakeRunRepo]:
    """Run until the WAIT node pauses, then resume; return both run repos."""
    monkeypatch.setattr("workflow_service.engine.dag._schedule_resume", AsyncMock())
    run = {"id": "run-1", "workflowId": "wf-1", "inputData": {}}
    workflow_repo = FakeWorkflowRepo(nodes=nodes, edges=edges)

    paused = FakeRunRepo(run={**run, "status": "QUEUED"})
    await _setup(monkeypatch, paused, workflow_repo, executors).execute("run-1")
    assert paused.status_history[-1] == "PAUSED"

    resumed = FakeRunRepo(run={**run, "status": "PAUSED"}, preloaded_steps=_saved_steps(paused))
    await _setup(monkeypatch, resumed, workflow_repo, executors).execute("run-1")
    assert resumed.status_history[-1] == "COMPLETED"
    return paused, resumed


@pytest.mark.parametrize("node_type,output", [
    ("CONDITION", {"result": True}),
    ("CONNECTOR", {"branch": "true"}),
])
@pytest.mark.parametrize("untaken_edge_first", [True, False])
async def test_resume_does_not_run_the_untaken_branch(
    monkeypatch, node_type, output, untaken_edge_first
) -> None:
    """The branch chosen before the pause still applies after it."""

    class _Branching:
        async def execute(self, config, context):
            return output

    nodes = [
        make_node("branching", node_type),
        make_node("wait", "WAIT"),
        make_node("yes", "ACT"),
        make_node("no", "ACT"),
        make_node("no_2", "ACT"),
    ]
    branch_edges = [make_edge("branching", "wait", "true"), make_edge("branching", "no", "false")]
    if untaken_edge_first:
        branch_edges.reverse()
    edges = [*branch_edges, make_edge("wait", "yes"), make_edge("no", "no_2")]

    paused, resumed = await _pause_then_resume(monkeypatch, nodes, edges, {
        node_type: _Branching,
        "WAIT": _LongWaitExecutor,
        "ACT": _OkExecutor,
    })

    assert resumed.final_step_status("wait") == "COMPLETED"
    assert resumed.final_step_status("yes") == "COMPLETED"
    for node_id in ("no", "no_2"):
        status = resumed.final_step_status(node_id) or paused.final_step_status(node_id)
        assert status == "SKIPPED"


async def test_resume_continues_past_node_skipped_by_error_policy(monkeypatch) -> None:
    """A step that failed with errorPolicy=SKIP before the pause must not drop the rest of the run."""
    contexts: list[dict] = []

    class _Fail:
        async def execute(self, config, context):
            raise RuntimeError("fail")

    class _Capture:
        async def execute(self, config, context):
            contexts.append(dict(context))
            return {"ok": True}

    nodes = [
        make_node("flaky", "FAIL_NODE", error_policy="SKIP"),
        make_node("wait", "WAIT"),
        make_node("after", "ACT"),
    ]
    edges = [make_edge("flaky", "wait"), make_edge("wait", "after")]

    paused, resumed = await _pause_then_resume(monkeypatch, nodes, edges, {
        "FAIL_NODE": _Fail,
        "WAIT": _LongWaitExecutor,
        "ACT": _Capture,
    })

    assert paused.final_step_status("flaky") == "SKIPPED"
    assert resumed.final_step_status("wait") == "COMPLETED"
    assert resumed.final_step_status("after") == "COMPLETED"
    assert resumed._nodes_created == ["after"]  # nothing recorded before the pause is redone
    assert contexts[0]["flaky"] == {"output": {}}
