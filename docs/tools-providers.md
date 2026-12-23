# Tool Providers

The tool system is a registry of async functions that the LLM can call during agent execution. Each integration lives in its own directory under `packages/shared/common/tools/providers/`.

## Registry

`packages/shared/common/tools/registry.py` exports a global `Registry` singleton. It is populated at import time — every provider registers itself when the module is first imported.

```python
from common.tools.registry import registry

registry.get_tools_by_provider("shopify")       # → [Tool, ...]
registry.get_tool_by_name("get_order_status", "shopify")  # → Tool
registry.get_provider_names()                   # → ["shopify", "gmail", ...]
registry.get_tools_metadata_by_provider("shopify")  # → [{"id": ..., "name": ..., "description": ...}]
```

Tool names are only unique within a provider: `get_products` and `get_order_status` exist in both `shopify` and `woocommerce`, and `create_ticket` in both `zendesk` and `hubspot`. Pass the provider slug to `get_tool_by_name` whenever you know it. Without it, the first registered provider wins.

## Registered providers

| Slug | Integration |
|---|---|
| `web` | Tavily web search |
| `knowledgebase` | Hybrid RAG (Milvus dense + sparse + Cohere rerank) |
| `shopify` | Product search, order lookup |
| `woocommerce` | WooCommerce product/order APIs |
| `zendesk` | Support ticket creation |
| `hubspot` | CRM: contacts, deals, companies |
| `gmail` | Email send/read (OAuth) |
| `gdrive` | Google Drive file access (OAuth) |
| `gcalendar` | Google Calendar events (OAuth) |
| `notion` | Notion pages and databases |
| `airtable` | Airtable bases and records |
| `outlook` | Outlook email (OAuth) |
| `slack` | Slack messaging |
| `memory` | Mem0 long-term memory |
| `aide` | Built-in helpdesk: create support tickets and sales leads (with human-in-the-loop confirmation on web) |
| `human_handoff` | Escalate to human agent |
| `calendly` | Calendly scheduling links |
| `calcom` | Cal.com booking (OAuth) |
| `ithinklogistics` | Logistics shipment tracking |

## Provider directory structure

```
packages/shared/common/tools/providers/<slug>/
├── __init__.py      # Provider class: get_all(), get_tool_by_name()
├── tools.py         # @tool decorated async functions
├── models.py        # Pydantic schemas for tool inputs/outputs
└── data.py          # TOOLS_DATA dict for introspection API
```

### `tools.py` — tool implementation

```python
from langchain_core.tools import tool
from common.tools.utils.writer import emit_update

@tool(response_format="content_and_artifact")
async def shopify_get_order(order_id: str, config: RunnableConfig) -> tuple[str, dict]:
    """Look up a Shopify order by ID."""
    await emit_update(config, "Fetching order from Shopify...")
    # ... call Shopify API ...
    return f"Order {order_id} status: shipped", {"order_id": order_id, "status": "shipped"}
```

Key points:
- `response_format="content_and_artifact"` — returns a `(text, artifact)` tuple
- `text` is returned to the LLM for reasoning
- `artifact` is accumulated and sent to the client as `end_of_chat`
- `await emit_update(config, message)` sends a `tool_call` SSE event to the client in real time
- `config: RunnableConfig` is injected by LangGraph; access agent config via `config["configurable"]`

### `data.py` — metadata for introspection

```python
TOOLS_DATA = {
    "shopify_get_order": {
        "id": "shopify_get_order",
        "name": "shopify_get_order",
        "description": "Look up a Shopify order by ID.",
    }
}
```

### `__init__.py` — provider class

```python
from common.tools.providers.shopify.tools import get_order_status

class ShopifyTools:
    @staticmethod
    def get_all() -> list:
        return [get_order_status]

    @staticmethod
    def get_tool_by_name(name: str):
        tools = {t.name: t for t in ShopifyTools.get_all()}
        return tools.get(name)
```

## OAuth token access

For OAuth integrations (Gmail, Google Drive, Outlook, etc.), tools retrieve tokens via the shared token manager:

```python
from common.infrastructure.redis import get_redis
from common.modules.token.repository import TokenRepository

creds = await TokenRepository(get_redis()).get_app_credentials(user_id, app_id, cache_key_name="gmail")
```

The token manager:
1. Checks Redis cache for a valid token
2. Falls back to Postgres (encrypted, AES)
3. Decrypts and caches the credentials for the session

## Google API requests

`google-api-python-client` requests block, so never call `request.execute()` from a tool directly. Pass the request to `execute_google_request` (`common/tools/utils/google_api.py`), as the Gmail, Google Calendar and Google Drive providers do through their `execute_*_request` helpers:

```python
return await execute_google_request(request, api_name="Gmail", semaphore=_semaphore)
```

It runs `execute()` in a worker thread and retries only transient failures (429, 5xx, a rate-limited 403, network errors) with backoff. Other errors (400, 401, 403, 404) are raised on the first attempt.

## REST API requests (`requests`)

Providers that call a JSON REST API with `requests` (Slack, Notion, Outlook) go through `execute_rest_request` (`common/tools/utils/rest_api.py`):

```python
return await execute_rest_request(
    method, url, api_name="Slack", semaphore=_semaphore, headers=headers, **kwargs
)
```

It runs the request in a worker thread with a default `(10, 30)` second connect/read timeout (pass `timeout=` to change it), retries only 429, 5xx and network errors with backoff, and raises `RestApiError` at once for anything else (400, 401, 403, 404 or a non-JSON body).

## Adding a new provider

1. **Create the directory**

   ```bash
   mkdir packages/shared/common/tools/providers/myprovider
   touch packages/shared/common/tools/providers/myprovider/__init__.py
   touch packages/shared/common/tools/providers/myprovider/tools.py
   touch packages/shared/common/tools/providers/myprovider/models.py
   touch packages/shared/common/tools/providers/myprovider/data.py
   ```

2. **Implement tools in `tools.py`**

   Follow the pattern above. Use `emit_update()` for progress events. Return `(str, dict)`.

3. **Add metadata to `data.py`**

   Fill in `TOOLS_DATA` with `id`, `name`, `description` for each tool.

4. **Expose via `__init__.py`**

   Implement `get_all()` and `get_tool_by_name()`.

5. **Register with the global registry**

   In `packages/shared/common/tools/registry.py`, import and register the new provider:

   ```python
   from common.tools.providers.myprovider import MyProviderTools
   registry.register("myprovider", MyProviderTools)
   ```

6. **Test**

   ```bash
   curl http://localhost:9005/api/tools/myprovider
   ```

   The new tools should appear in the response.

## Knowledgebase tool (RAG)

The `knowledgebase` provider is special — it performs hybrid search over the agent's knowledge base in Milvus. It is automatically enabled when the agent config has `entity_ids` or `folder_ids`. No explicit app or skill configuration is needed.

Search pipeline: dense embedding (OpenAI `text-embedding-3-large`, 3072 dims) + sparse BM25 → merge + deduplicate → optional Cohere rerank → return top-k chunks.

Source: `app/modules/common/retrieval/service.py`
