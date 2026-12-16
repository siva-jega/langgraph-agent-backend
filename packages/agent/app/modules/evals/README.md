# Web agent evaluations

Use the [evaluation CLI](cli.py) and [runner](runner.py) to compare tool selection and response quality across agent versions. Start at the repository root after the [workspace setup](../../../../../docs/setup.md).

## Validate the sample offline

```bash
uv run python -m app.modules.evals.cli upload-dataset --dry-run \
  --name web_agent_v1 --path packages/agent/eval/datasets/web_agent_v1.json
```

This reads the local examples and checks their schema. It requires no LangSmith upload or model call. Use the [sample cases](../../../eval/datasets/web_agent_v1.json) to inspect the inputs.

## Datasets

The [datasets folder](../../../eval/datasets) holds 85 evaluation cases and a five-case fixture for unit tests. The cases use fictional stores and placeholder agent IDs.

| File | Cases | Purpose |
| --- | --- | --- |
| `shopify_kb_demo_store_v1.json` | 42 | Knowledge-base and Shopify questions for the RAG judges and trajectory |
| `skills_routing_v2.json` | 23 | Tool routing only (`--routing-only`) |
| `web_agent_v1.json` | 20 | General web-agent behaviour, including multi-turn cases |
| `web_agent_template_v1.json` | 5 | Fixture for runner unit tests; not an evaluation set |

## What gets measured

The [default bundle](judges/__init__.py) runs four evaluators. Three use model judgments and one compares tool calls programmatically.

| Evaluator | What it measures |
| --- | --- |
| `faithfulness` | Whether the retrieved evidence supports the reply |
| `response_relevancy` | Whether the answer addresses the question |
| `context_precision` | Whether the retrieved chunks were useful |
| `trajectory` | How the tool calls compare with the expected tools |

Use `--routing-only` for trajectory scoring alone. An optional [answer correctness judge](judges/llm.py) can score a case against its `golden_reply` rubric. It is excluded from the default bundle.

## Run an experiment in staging

Use an isolated test store and synthetic cases. Live runs require your own model and LangSmith credentials and may incur charges. Keep credentials outside Git. Enable `stub_write_tools` for cases that exercise write actions.

1. Set up a test agent and its tools in your staging environment. Use a copy of the dataset and replace the example agent IDs with your own.
2. Configure `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, the model provider and the staging database. See the [setup guide](../../../../../docs/setup.md).
3. Validate the edited file with `--dry-run`. To upload, repeat the command without that flag. The [uploader](dataset.py) matches existing examples by case ID.
4. Run the experiment and inspect the LangSmith comparison view.

```bash
uv run python -m app.modules.evals.cli run --dataset web_agent_v1 --experiment prompt-review
uv run python -m app.modules.evals.cli list-runs --dataset web_agent_v1
```

The [HTTP handler](route.py) supports triggering experiments in a configured deployment. The [repository CI workflow](../../../../../.github/workflows/ci.yml) runs offline tests. It does not upload datasets or start paid evaluations.

## Reading the LangSmith dashboard

For each experiment, the **Comparison view** shows per-case rows with one
column per evaluator. Click into any case to see:

- The full trace (every chain step — trim, llm, tools, escalation_check)
- The retrieved context (what each tool returned)
- The reply
- Per-evaluator score + comment + extras (e.g. trajectory's
  `{missing, unexpected, expected, actual}`)

**Filters worth pinning**:

- `prompt_builder_version = X.Y.Z` — focus on one prompt iteration
- `metadata.git_sha = <sha>` — exact commit
- `score < 0.7` — find regressions fast

**Comparison workflow**: open two experiments side-by-side and LangSmith
auto-diffs scores per case. Use this to confirm a prompt change improved the
metric you targeted without regressing others.

---

## Adding a new case

**Single-turn case** — just add an entry:

```json
{
  "id": "product-005",
  "query": "do you have winter boots?",
  "agent_id": "<staging-uuid>",
  "expected_tools": ["get_products"],
  "tags": ["product"]
}
```

**Multi-turn case** — share a `chat_id` (UUID) across turns and order them
with `sequence`. The runner uses the case's `chat_id` as the LangGraph
thread_id (scoped per eval run), so the production checkpointer threads
history naturally — same code path as a real conversation.

Use `score_judges: false` on setup turns so they accumulate context without
dragging down judge averages:

```json
{ "id": "refund-1", "query": "my order is broken", "agent_id": "<uuid>",
  "chat_id": "b8e07461-ec47-47e2-81a5-8ac8fd637522", "sequence": 1,
  "score_judges": false, "expected_tools": [] },

{ "id": "refund-2", "query": "Aditya, adi@example.com", "agent_id": "<uuid>",
  "chat_id": "b8e07461-ec47-47e2-81a5-8ac8fd637522", "sequence": 2,
  "score_judges": false, "expected_tools": [] },

{ "id": "refund-3", "query": "yes please", "agent_id": "<uuid>",
  "chat_id": "b8e07461-ec47-47e2-81a5-8ac8fd637522", "sequence": 3,
  "expected_tools": ["create_ticket_aide"], "tags": ["confirmation"] }
```

Generate a fresh UUID for every new conversation (e.g. `uuidgen` or
`python -c "import uuid; print(uuid.uuid4())"`). Re-using UUIDs across
different conversations would conflate their histories.

Then re-upload:

```
uv run python -m app.modules.evals.cli upload-dataset --name web_agent_v1 --path path/to/cases.json
```

**Side-effect safety**: for cases that exercise non-interrupt write tools
(`send_email`, Slack send, HubSpot writes, calendar bookings), add
`"stub_write_tools": true` to capture their args without firing.

---

## Adding a new metric

1. Write the evaluator at `app/modules/evals/judges/`. Signature:

   ```python
   async def my_evaluator(run, example) -> dict:
       # run.outputs has reply, tool_calls, retrieved_contexts
       # example.outputs has expected_tools, golden_reply
       return {"key": "my_metric", "score": 0.0, "comment": "..."}
   ```

2. Add to `default_judges()` in `app/modules/evals/judges/__init__.py`.
3. The next `aevaluate` call picks it up — no LangSmith-side configuration
   needed.

---

## Tool execution policy during evals

| Tool category | Behavior during eval | Why |
|---|---|---|
| KB search, product search, order status, gmail/calendar **search** | Real API calls | Need real retrieval data for RAG scoring |
| `create_ticket_aide`, `create_lead_aide`, `human_handoff_trigger` (web) | Real call hits the interrupt → no record persisted | Interrupt-style tools pause for form submission; no submitter during eval, so no side effect |
| `send_email`, `slack_send_message`, `book_meeting_*`, HubSpot writes | Real API calls against the eval account's sandbox apps | These are non-interrupt; the eval user's connected apps must be sandbox-only |
| Anything with `stub_write_tools: true` in the case | Args captured, no execution | Opt-in safety for cases that might touch external services you don't control |

---

## Troubleshooting

**"AgentsRepository.get_config returned None"** — the `agent_id` in your case
doesn't exist in the staging Postgres. Verify the agent exists and
`DATABASE_URL` points at the right DB.

**Trace shows up empty** — confirm `LANGSMITH_API_KEY` is set on the agent
service. `langsmith` SDK silently no-ops without it.

**Judge scores all 0.0** — usually an OpenAI auth issue. Check
`OPENAI_API_KEY` is set; the LLM judges call OpenAI (model set by
`JUDGE_MODEL` in [judges/llm.py](judges/llm.py)). Check the
`comment` field on the failed scores — exceptions are surfaced there.

**Experiment URL wrong** — the URL builder is best-effort and works for
hosted LangSmith. If you're on a self-hosted instance, override
`LANGSMITH_ENDPOINT`; the URL builder mirrors it.

**Local install fails** — `.venv` may be owned by root from a prior Docker
run. Fix with `sudo chown -R "$(whoami)" .venv && uv sync`.

---

## Files

```
app/modules/evals/
├── __init__.py
├── dataset.py        Case Pydantic model, JSON loader, LangSmith dataset upload
├── tool_stubs.py     Opt-in stub wrapper for non-interrupt write tools
├── runner.py         predict(inputs) + run_dataset() — orchestrates aevaluate
├── route.py          POST /evals/runs, GET /evals/runs/{run_id}
├── cli.py            python -m app.modules.evals.cli ...
├── reasoning.py      Optional tool-choice explanation columns (--explain-tool-choice)
├── judges/
│   ├── __init__.py        default_judges() and routing_judges() bundles
│   ├── llm.py             Custom LLM judges: faithfulness, response relevancy,
│   │                      context precision, answer correctness (not RAGAS)
│   └── programmatic.py    trajectory
└── README.md         this file
```
