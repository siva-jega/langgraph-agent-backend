"""The HTTP API must serve rows whose jsonb columns come from a real Postgres.

asyncpg hands jsonb back as text, which fake repositories returning dicts cannot show.
"""

import httpx
import pytest
import pytest_asyncio

from tests.integration.factories import make_run, seed_graph
from workflow_service.core.config import app_settings
from workflow_service.engine.dag import DagExecutor
from workflow_service.main import app
from workflow_service.modules.runs import service as runs_service

pytestmark = pytest.mark.integration

ORDER = {"data": {"orderId": "1001", "items": [{"sku": "A1", "qty": 2}]}}


@pytest_asyncio.fixture
async def workflow(pg_pool, workspace_seed):
    """An active workflow: a manual trigger feeding a condition on the order id."""
    return await seed_graph(
        pg_pool,
        workspace_seed["workspace_id"],
        nodes=[
            {"node_id": "start", "type": "MANUAL", "category": "TRIGGER", "config": {"color": "blue"}},
            {
                "node_id": "check",
                "type": "CONDITION",
                "category": "CONDITION",
                "input_parameters": [
                    {
                        "key": "conditions",
                        "value": {
                            "combinator": "AND",
                            "rules": [
                                {
                                    "left": "{{ $__run__.inputData.data.orderId }}",
                                    "operator": "equals",
                                    "right": "1001",
                                }
                            ],
                        },
                    }
                ],
            },
        ],
        edges=[{"source": "start", "target": "check"}],
        status="ACTIVE",
    )


@pytest_asyncio.fixture
async def client(workspace_seed):
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    headers = {
        "x-internal-secret": app_settings.INTERNAL_SECRET or "unset",
        "x-workspace-id": workspace_seed["workspace_id"],
    }
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api", headers=headers) as c:
        yield c


async def test_get_workflow_returns_node_json(client, workflow):
    response = await client.get(f"/workflows/{workflow['id']}")

    assert response.status_code == 200, response.text
    nodes = {n["nodeId"]: n for n in response.json()["nodes"]}
    assert nodes["start"]["config"] == {"color": "blue"}
    assert nodes["check"]["inputParameters"][0]["key"] == "conditions"
    assert nodes["check"]["outputParameters"] == []


async def test_publish_workflow_reports_success(client, workflow):
    response = await client.patch(f"/workflows/{workflow['id']}/publish")

    assert response.status_code == 200, response.text
    assert response.json()["version"] == workflow["version"] + 1


async def test_run_list_and_detail_return_input_and_output(client, workflow, pg_pool):
    run = await make_run(pg_pool, workflow["id"], input_data=ORDER)
    await DagExecutor().execute(run["id"])

    listed = await client.get(f"/workflows/{workflow['id']}/runs")
    detail = await client.get(f"/workflows/{workflow['id']}/runs/{run['id']}")

    assert listed.status_code == 200, listed.text
    assert listed.json()["data"][0]["inputData"] == ORDER
    assert detail.status_code == 200, detail.text
    assert detail.json()["inputData"] == ORDER
    outputs = {n["nodeId"]: n["outputData"] for n in detail.json()["nodes"]}
    assert outputs["check"] == {"result": True}


async def test_retried_run_executes_with_the_original_input(client, workflow, pg_pool, run_repo, monkeypatch):
    async def _enqueue(run_id: str, workflow_id: str) -> None:
        return None

    monkeypatch.setattr(runs_service, "enqueue_run", _enqueue)
    failed = await make_run(pg_pool, workflow["id"], input_data=ORDER)
    await run_repo.update_status(failed["id"], "FAILED")

    response = await client.post(f"/workflows/{workflow['id']}/runs/{failed['id']}/retry")
    assert response.status_code == 200, response.text
    retry_id = response.json()["runId"]
    await DagExecutor().execute(retry_id)

    stored_type = await pg_pool.fetchval(
        'SELECT jsonb_typeof("inputData") FROM public."WorkflowRuns" WHERE id = $1', retry_id
    )
    assert stored_type == "object"
    steps = {s["nodeId"]: s for s in await run_repo.get_run_steps(retry_id)}
    assert steps["check"]["outputData"] == {"result": True}
