# E-commerce Support Agent

[![ci](https://github.com/siva-jega/langgraph-agent-backend/actions/workflows/ci.yml/badge.svg)](https://github.com/siva-jega/langgraph-agent-backend/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![LangGraph](https://img.shields.io/badge/LangGraph-agents-1C3C3C)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**An AI customer-support agent for online stores, built with LangGraph and FastAPI.** It answers shoppers on a web chat widget, WhatsApp, Instagram, Messenger and email. It looks up live products and orders in Shopify or WooCommerce, tracks shipments, answers policy questions from a knowledge base with retrieval-augmented generation, opens support tickets with human approval, and hands off to a person when needed. A second service runs no-code automation workflows on a queue.

> This is a demo/reference implementation that I built to explore production-style agent engineering: streaming, state, tools, human-in-the-loop, evals and observability. It needs your own API keys and stores to talk to.

## What's inside

| Area | Highlights |
|---|---|
| **Agent runtime** | LangGraph ReAct graph with token streaming over SSE, Postgres checkpointing for multi-turn memory, a retry loop with backoff, and per-agent model selection (OpenAI, Gemini or any OpenAI-compatible gateway) |
| **Channels** | Web widget, plus WhatsApp, Instagram and Messenger (Meta) and Gmail adapters. Each has a channel-specific system prompt and tool variant, because messaging apps can't render confirmation forms. |
| **Tools (20+ providers)** | Shopify and WooCommerce catalog, orders and checkout · Delhivery, DTDC, Shiprocket, iThink and WareIQ tracking · HubSpot, Zendesk, Notion, Airtable, Slack · Gmail, Outlook, Google Calendar, Cal.com, Calendly · web search · long-term memory |
| **Knowledge base** | Hybrid retrieval in Milvus (dense `text-embedding-3-large` + sparse BM25) with optional Cohere rerank, plus Shopify product cards |
| **Human in the loop** | On the web, ticket and lead creation pauses the graph with `interrupt()` for the shopper to confirm. On messaging channels, the agent reads the details back before writing. There's also a human-handoff trigger. |
| **Workflow engine** | DAG workflows (condition, HTTP request, connector, send message, wait) started by triggers or manually, queued on SQS, executed by a concurrent worker, with safe retries of failed runs |
| **Evals** | LangSmith datasets and experiments: trajectory checks plus LLM judges for faithfulness, response relevancy and context precision |
| **Operations** | `/health` and `/ready` probes with dependency checks and a `doctor` CLI · JSON logs with correlation and trace IDs · OpenTelemetry · Docker image · CI |

## Architecture

```mermaid
flowchart LR
    subgraph Clients
        W[Web chat widget]
        M[WhatsApp · Instagram · Messenger · Gmail]
        D[Merchant dashboard]
    end
    W -- SSE --> A
    M -- webhooks / SQS --> A
    D -- copilot, workflows --> A & WF

    subgraph A[Agent service · FastAPI :9005]
        G[LangGraph ReAct graph] --> T[Tool registry<br/>20+ providers]
        G --> H[Human-in-the-loop<br/>interrupt / read-back]
    end
    T --> S[(Shopify / WooCommerce<br/>carriers / CRMs)]
    G --> KB[(Milvus<br/>hybrid search)]
    G --> PG[(Postgres<br/>checkpoints, chats)]
    A --> R[(Redis cache)]

    subgraph WF[Workflow service · FastAPI :9006]
        API[Runs & triggers API] -- enqueue --> Q[(SQS)]
        Q --> WK[Worker → DAG executor]
    end
```

More detail: [architecture](docs/architecture.md) · [agent flow](docs/agent-flow.md) · [tools](docs/tools-providers.md) · [infrastructure](docs/infrastructure.md) · [API](docs/api.md) · [deployment](docs/deployment.md)

## Run the offline tests

To inspect the agent without connecting a store or paying for model calls, install [uv](https://github.com/astral-sh/uv) and run the two unit suites from the repository root. The [readiness tests](packages/agent/tests/test_readiness.py) show how the service handles unavailable dependencies.

```bash
uv sync --locked --all-packages
uv run pytest -q -m "not integration"
(cd packages/workflow && uv run pytest -q -m "not integration")
```

## Quick start

Requirements: Python 3.11+, [uv](https://github.com/astral-sh/uv), Docker.

```bash
git clone https://github.com/siva-jega/langgraph-agent-backend && cd langgraph-agent-backend
uv sync --locked --all-packages                       # install all workspace packages
cp .env.example .env                         # add OPENAI_API_KEY to chat; defaults target the local stack
docker compose --profile infra up -d         # Postgres, Redis, ElasticMQ (SQS)
./run.sh                                     # workflow service :9006 in background, agent :9005
python scripts/doctor.py --base-url http://127.0.0.1:9005
```

Expected doctor output (Milvus shows `skipped` until you set `MILVUS_URI`):

```text
OK   /health  HTTP 200
OK   /ready   HTTP 200
     checkpointer: ok
     postgres: ok
     redis: ok
     milvus_client: skipped
```

API docs: <http://127.0.0.1:9005/docs>. The full walkthrough, including Milvus and running everything in containers, is in [docs/setup.md](docs/setup.md).

## Continuous integration

[GitHub Actions](.github/workflows/ci.yml) runs Ruff, both offline suites, workflow integration tests on PostgreSQL 16 and a Compose configuration check on each push to main and on pull requests. [Run the database tests locally](docs/setup.md#workflow-integration-tests). Live storefront and model integrations require separate credentials.

## Repository layout

```text
packages/
  agent/        FastAPI agent service: graphs (agent, copilot, channels), evals, routes
  workflow/     FastAPI workflow service: DAG engine, nodes, triggers, SQS worker
  shared/       `common.*` library: Postgres/Redis/Milvus clients, tool providers, SQL queries
scripts/        doctor.py (readiness check), milvus-script.py (collection bootstrap)
docs/           architecture, setup, API, deployment, tools, infrastructure
docker/         ElasticMQ queue config for local development
```

## Design notes

- **One tool, two runtimes.** On the web, write actions (tickets, leads, custom skills) use LangGraph `interrupt()` so the shopper confirms in a form. Messaging channels can't render forms, so a channel variant of each tool is bound. Its argument schema is generated from the merchant's configured fields, and the prompt makes the model read values back before calling.
- **Queue-backed workflows.** Run requests are persisted first and then enqueued to SQS. If enqueueing fails, the run is marked `FAILED` and the API returns 503, so it never claims success it can't deliver. Retries create a new run from the saved input.
- **Readiness you can trust.** `/ready` checks each configured dependency with a timeout, caches the result briefly, and reports `skipped` for anything you haven't configured.

## Limitations

- End-user authentication is expected at a gateway or dashboard backend in front of this service. It doesn't validate user JWTs itself.
- Human handoff and OAuth app credentials rely on a separate dashboard backend (`NESTJS_URL`), which isn't part of this repo. Without it, those features are inactive.
- The PostgreSQL tests cover the tables the workflow service uses. Compatibility with the full dashboard schema still needs a separate run against its Prisma migrations.

## License

[MIT](LICENSE)
