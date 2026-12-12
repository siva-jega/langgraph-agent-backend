# Deployment

## Docker image

```bash
docker build -t ecommerce-support-agent .
```

One multi-stage image serves both services; the command decides which one runs.

| Stage | Base | Purpose |
|---|---|---|
| `builder` | `python:3.12-slim` | `uv sync --frozen` for the agent and workflow packages |
| `prod` | `python:3.12-slim` | Copies the virtualenv and source; no compilers or `uv` |

```bash
docker run -p 9005:9005 --env-file .env ecommerce-support-agent uvicorn app.main:app --host 0.0.0.0 --port 9005
docker run -p 9006:9006 --env-file .env ecommerce-support-agent uvicorn workflow_service.main:app --host 0.0.0.0 --port 9006
```

## Docker Compose

```bash
docker compose --profile infra --profile app up --build
```

This starts Postgres, Redis, ElasticMQ (SQS-compatible), the agent on `9005` and the workflow service on `9006`. Service-to-service URLs are set in `docker-compose.yml`. API keys come from `.env`.

For WooCommerce tool development there is a separate stack: `docker compose -f docker-compose.woocommerce.yml up`.

## Production checklist

- Use managed Postgres, Redis and SQS. Point `DATABASE_URL`, `CHECKPOINTER_URL`, `REDIS_URI` and `WORKFLOW_QUEUE_URL` at them.
- Set `LOG_FORMAT=json` and an OTLP endpoint (`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`) so logs carry correlation and trace IDs.
- Put the services behind your API gateway or dashboard backend. End users are authenticated there, and internal routes require `x-internal-secret`.
- Size the SQS visibility timeout (`SQS_VISIBILITY_TIMEOUT`, default 300 s) above your slowest workflow run.

## Health probes

| Port | Service | Liveness | Readiness |
|---|---|---|---|
| `9005` | agent | `GET /health` | `GET /ready`: 200 when Postgres, Redis, the checkpointer and the Milvus client are ready; 503 otherwise |
| `9006` | workflow | `GET /health` | n/a |

## CI

`.github/workflows/ci.yml` runs on every push and pull request:

1. `uv sync --all-packages --frozen`
2. `ruff check .`
3. Agent unit tests (`pytest -m "not integration"`)
4. Workflow unit tests
5. Docker Compose file validation

## Observability

- **Logs.** JSON to stdout with correlation, trace and span IDs (`LOG_FORMAT=json`).
- **Tracing.** OpenTelemetry auto-instrumentation for FastAPI, asyncpg and requests.
- **LLM evals.** The eval harness pushes datasets and experiments to LangSmith (`python -m app.modules.evals.cli`).
