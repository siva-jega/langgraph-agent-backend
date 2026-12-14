"""
Integration test fixtures.

Requires:
  DATABASE_URL pointing to a disposable Postgres database ending in _test.
  Apply tests/integration/fixture.sql or the dashboard migrations first.

Each test gets its own asyncpg pool (function-scoped) so there are no
event-loop sharing issues with pytest-asyncio >= 1.x.
"""
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio

from common.infrastructure.postgres import PostgresClient, set_pg, clear_pg
from workflow_service.modules.runs.repository import RunRepository
from workflow_service.modules.workflows.repository import WorkflowRepository
from tests.integration.factories import (  # noqa: F401 — re-exported for test use
    make_workflow,
    make_node,
    make_edge,
    make_run,
    seed_graph,
)


# ── helpers ───────────────────────────────────────────────────────────────────

def _db_url() -> str:
    url = os.environ.get("DATABASE_URL", "")
    if not urlsplit(url).path.endswith("_test"):
        raise RuntimeError("Set DATABASE_URL to a database whose name ends in _test")
    return url


# ── per-test pool & pg setup ─────────────────────────────────────────────────

@pytest_asyncio.fixture
async def pg_pool():
    """Asyncpg pool per test. Sets the global get_pg() singleton for repos."""
    pool = await asyncpg.create_pool(_db_url(), min_size=1, max_size=3)
    try:
        if not (await pool.fetchval("SELECT current_database()")).endswith("_test"):
            raise RuntimeError("Connected to a database without the _test suffix")
        set_pg(PostgresClient(pool))
        yield pool
    finally:
        clear_pg()
        await pool.close()


# ── workspace/user seed ─────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def workspace_seed(pg_pool):
    """Creates a User + Workspace for the test."""
    user_id = str(uuid4())
    ws_id = str(uuid4())
    async with pg_pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            INSERT INTO public."User" (id, email, name, "emailVerified", "createdAt", "updatedAt")
            VALUES ($1, $2, $3, true, now(), now())
            """,
            user_id,
            f"integration-test-{user_id[:8]}@example.com",
            "Integration Test User",
        )
        await conn.execute(
            """
            INSERT INTO public."Workspace" (id, name, "ownerId", "createdAt", "updatedAt")
            VALUES ($1, $2, $3, now(), now())
            """,
            ws_id,
            "Integration Test Workspace",
            user_id,
        )
    yield {"user_id": user_id, "workspace_id": ws_id}

    # Only remove data owned by this test. Other workspaces can share the DB.
    async with pg_pool.acquire() as conn, conn.transaction():
        await conn.execute(
            'DELETE FROM public."Workflows" WHERE "workspaceId" = $1', ws_id
        )
        await conn.execute('DELETE FROM public."Workspace" WHERE id = $1', ws_id)
        await conn.execute('DELETE FROM public."User" WHERE id = $1', user_id)


# ── expose repos for tests ────────────────────────────────────────────────────

@pytest.fixture
def run_repo(pg_pool):
    return RunRepository()


@pytest.fixture
def workflow_repo(pg_pool):
    return WorkflowRepository()
