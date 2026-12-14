# Local Development Setup

## Requirements

| Tool | Version |
|---|---|
| Python | 3.11 or newer (tested on 3.12 and 3.13) |
| [uv](https://github.com/astral-sh/uv) | 0.5 or newer |
| Docker + Docker Compose v2 | for Postgres, Redis and the SQS emulator |
| Milvus / Zilliz Cloud | optional — only needed for knowledge-base retrieval |

## Repository structure

This is a **uv workspace** with three packages that share one lockfile:

```text
langgraph-agent-backend/
├── packages/
│   ├── shared/      # library importable as `common.*` (infra clients, tools, SQL)
│   ├── agent/       # agent service — FastAPI on port 9005
│   └── workflow/    # workflow service — FastAPI on port 9006
├── pyproject.toml   # workspace definition, pytest + ruff config
├── uv.lock
└── docker-compose.yml
```

## 1. Install

```bash
git clone https://github.com/siva-jega/langgraph-agent-backend
cd langgraph-agent-backend
uv sync --locked --all-packages          # creates .venv with all three packages and dev tools
```

## 2. Configure

```bash
cp .env.example .env
```

The defaults in `.env.example` already point at the local infrastructure below. To have real conversations, set `OPENAI_API_KEY` (or `OPENAI_API_BASE` for any OpenAI-compatible gateway). Every other integration key is optional and only needed when you use that tool.

## 3. Start the backing services

```bash
docker compose --profile infra up -d     # Postgres :5432, Redis :6379, ElasticMQ (SQS) :9324
```

ElasticMQ creates the `workflow-runs` queue from [`docker/elasticmq.conf`](../docker/elasticmq.conf). LangGraph creates its checkpoint tables in Postgres on first use.

### Milvus (optional)

Knowledge-base search needs a Milvus collection. Either create a free [Zilliz Cloud](https://zilliz.com/cloud) cluster or run Milvus standalone, set `MILVUS_URI` / `MILVUS_TOKEN`, then bootstrap the collection once:

```bash
uv run python scripts/milvus-script.py
```

### GeoIP (optional)

New chats are enriched with an approximate location when `packages/agent/app/db/geo/GeoLite2-City.mmdb` exists. The database isn't committed. Download it with a free MaxMind account if you want this.

## 4. Run the services

```bash
./run.sh                         # workflow service in the background, agent in the foreground
```

Or individually: `./packages/agent/run.sh` (port 9005) and `./packages/workflow/run.sh` (port 9006). Both use `uvicorn --reload`.

To run everything in containers instead:

```bash
docker compose --profile infra --profile app up --build
```

## 5. Verify

```bash
python scripts/doctor.py --base-url http://127.0.0.1:9005
# OK   /health  HTTP 200
# OK   /ready   HTTP 200
#      checkpointer: ok
#      postgres: ok
#      redis: ok
#      milvus_client: ok        (or "skipped" when MILVUS_URI is empty)

curl http://127.0.0.1:9005/api/tools     # registered tool providers
curl http://127.0.0.1:9006/health        # workflow service
```

Interactive API docs are at <http://127.0.0.1:9005/docs>.

## Running tests

```bash
uv run pytest -m "not integration"                                       # agent package (pytest config in pyproject.toml)
(cd packages/workflow && uv run pytest -m "not integration")             # workflow package
uvx ruff check .
```

### Workflow integration tests

CI runs the workflow repository and DAG execution tests on a fresh PostgreSQL 16 instance. The [SQL fixture](../packages/workflow/tests/integration/fixture.sql) defines the subset of public tables and enums these tests use. HTTP and email calls are intercepted. The dashboard owns the full schema and migrations.

With a local Postgres server and the PostgreSQL command-line tools installed, run from the repository root in a shell with database creation privileges.

```bash
createdb -h 127.0.0.1 -U postgres workflow_test
export DATABASE_URL=postgresql://postgres@127.0.0.1:5432/workflow_test
cd packages/workflow
psql "$DATABASE_URL" -X -v ON_ERROR_STOP=1 -f tests/integration/fixture.sql
uv run pytest -q tests/integration -m integration
```

Use a fresh disposable database ending in `_test`. Apply the fixture once, then repeat the pytest command for later runs. Each test cleans up its own workspace. To check compatibility with the full dashboard schema, prepare a separate disposable database using the dashboard's Prisma migrations and skip the fixture step.

## Common issues

| Symptom | Fix |
|---|---|
| `/ready` reports `postgres: error` | Postgres isn't running or `DATABASE_URL` is wrong. Check with `docker compose ps`. |
| Workflow log says `WORKFLOW_QUEUE_URL is not set` | Set it (the `.env.example` default targets ElasticMQ). The worker can't start without a queue. |
| `MilvusException: collection not found` | Run `uv run python scripts/milvus-script.py` once. |
| Import errors when starting a service | Start through `run.sh` or `uv run --package <agent-service or workflow-service>`, so the right workspace package is active. |
