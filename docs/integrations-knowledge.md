Last updated: 2026-11-22

# Knowledge and MCP integrations

How the assistant, the agents and outside MCP clients reach knowledge. Six separate mechanisms; each is configured in its own place.

| Mechanism | Module | Configured in | Stored in |
|---|---|---|---|
| Knowledge sources | `knowledge` | Harness view, Sources | Postgres `knowledge_sources` |
| Routing guide | `knowledge` | Harness view, Instructions | `data/knowledge_instructions.md` |
| Second Brain search | `second_brain` | environment variables | nothing |
| Assistant document lookup | `assistant` | assistant config | Postgres `assistant_settings` |
| MCP servers for the assistant | `assistant` | Settings, MCP Servers | Postgres `mcp_servers`, one row per server |
| The dashboard as an MCP server | `dashboard_mcp` | `DASHBOARD_MCP_TOKEN` | nothing |

## Knowledge sources (`knowledge` module)

A registry of external sources. Each row has `name`, `kind`, `description`, `config` and `enabled`. The `description` is the routing signal: a model reads the descriptions and picks which sources to query.

Routes under `/api/knowledge`: `GET|POST /sources`, `GET|PUT|DELETE /sources/{id}`, `POST /sources/{id}/test` (runs a one-result search and reports `ok` or the error), `GET /search?q=&sources=a,b&limit=` (fans out to every enabled source, or the named ones; a failing source returns its own `error` and does not fail the call).

One kind exists: `qdrant` (`backend/modules/knowledge/backends.py`). A create with any other kind is a 400. The query is embedded by a hosted API, then sent to `POST {url}/collections/{collection}/points/query`.

| Config key | Default | Meaning |
|---|---|---|
| `url` | required | Qdrant base URL |
| `collection` | required | Collection name |
| `vector_name` | `dense` | Named vector to query; blank for an unnamed vector |
| `text_payload_key` | `text` | Payload field returned as the result text |
| `api_key_secret` | none | `$NAME` reference (or plain value) sent as Qdrant's `api-key` header |
| `embedder` | `openai` | `openai` or `voyage` |
| `embed_model` | `text-embedding-3-large` | OpenAI model; must match what built the collection |
| `openai_key_secret` | `$OPENAI_API_KEY` | Key for the OpenAI embedder |
| `voyage_key_secret` | `$VOYAGE_API_KEY` | Key for the Voyage embedder (model fixed to `voyage-3`) |

Who reads sources: the `/search` route, and the dashboard MCP tools `list_knowledge_sources` and `search_knowledge` (below). The Connectors panel in the same view sets `knowledge_enabled` on an MCP server (`GET /connectors`, `PUT /connectors/{id}`); the flag is stored and listed, and nothing in the backend filters on it.

Not built: any kind other than `qdrant`; a self-hosted or OpenAI-compatible embedding endpoint for sources; hybrid (sparse plus dense) queries.

## Routing guide

`GET|PUT /api/knowledge/instructions` reads and saves one markdown document that tells an agent which source or connector to use for what. Until it is saved once, the route returns a built-in template with `exists: false`.

## Second Brain (`second_brain` module)

`GET /api/second-brain/search` fans out over the notes vault full-text index, a set of Qdrant collections, recent errors, messages and agent runs. The Qdrant part (`backend/modules/second_brain/qdrant.py`) is wired by environment, not per source:

| Variable | Meaning |
|---|---|
| `QDRANT_URL` | Qdrant server |
| `QDRANT_API_KEY` | Optional; sent as the `api-key` header |
| `SB_COLLECTIONS` | Comma-separated collections, all searched and merged by score |
| `EMBED_BASE_URL` | OpenAI-compatible embedding endpoint (`/embeddings` is appended) |
| `EMBED_MODEL` | Embedding model; must match what built the collections |

`QDRANT_URL`, `SB_COLLECTIONS` and `EMBED_BASE_URL` have no default since 2026-11-24. Until all three are set the Qdrant part is off: no call leaves the app, the `memory` part of the answer is `{"configured": false, "error": "not configured: ...", "results": []}` and `GET /api/second-brain/stats` reports `qdrant_configured: false`. The other parts still answer. `EMBED_MODEL` defaults to `qwen3-embedding:8b-q8_0`. Queries are embedded with a fixed instruction prefix and searched dense-only on the vector named `dense`. When the embedding call fails the memory part returns an error and the other parts still answer.

## Assistant document lookup (`assistant` module)

When `qdrant_url` and `qdrant_collection` are set in the assistant config (`POST /api/assistant/config`), each chat turn runs the last user message against that collection and adds up to five hits to the system prompt under "Relevant Documentation" (`backend/modules/assistant/rag.py`). This is a text match through Qdrant's scroll API on the payload fields `text` and `content`, not a vector search: no embedding is computed. It does not use the knowledge sources above.

## MCP servers for the assistant (`assistant` module)

External tools the assistant can call. Edited in Settings, MCP Servers, over `/api/mcp/servers` (list, add, update, delete, `/{id}/test`, `/{id}/tools`).

| Field | Meaning |
|---|---|
| `name`, `description` | Shown in the UI and to the model |
| `url` | Streamable-HTTP endpoint. `https://<host>` and `https://<host>/mcp` are treated as the same server, so `/mcp` is never appended twice. |
| `token` | Optional bearer. A pasted value is Fernet-encrypted in the server's row; a `$NAME` reference is stored as is. Never returned: the list shows `configured` or the reference name. |
| `enabled` | Off hides the server's tools |
| `instances` | Instance ids the server is visible from; empty means every instance |
| `confirm` | `writes` (default), `all` or `none`: which tool calls need an operator click. Read from the stored record; the Settings form and the update route do not set it. |

Adding a server tests the connection first and refuses to save one that does not answer. A tool is treated as read-only from its MCP annotations (`destructiveHint` wins over `readOnlyHint`), then from the known n8n-mcp tool names; anything else counts as a write and goes through the confirm and reject gate in `security.md`. `AGD_ASSISTANT_CONFIRM_MCP=false` switches the MCP half of that gate off; `AGD_ASSISTANT_AUTORUN=true` switches the whole gate off.

## The dashboard as an MCP server (`dashboard_mcp` module)

n8n Agency's own data is exposed to MCP clients at `/api/mcp-dashboard` (streamable HTTP, JSON-RPC at that exact path).

Tools: `list_workflows`, `get_workflow`, `list_executions`, `list_errors`, `list_n8n_instances`, `list_secrets_metadata` (names only), `list_mcp_servers`, `list_messages`, `get_status`, `search_notes`, `read_note`, `write_note`, `append_note`, `list_backlinks`, `list_note_tags`, `search_context` (the Second Brain search), `list_knowledge_sources`, `search_knowledge`. The two note writers are the only tools that change anything. There is no tool that runs or edits a workflow.

Access, first match wins:

| Caller | Result |
|---|---|
| Bearer equal to `DASHBOARD_MCP_TOKEN` | allowed |
| No login enforced (`AGD_AUTH_MODE=edge`) and `AGD_REQUIRE_AUTH` off | allowed without any credential |
| A signed-in or edge identity with at least the operator role | allowed |
| Anyone else | 401 without an identity, 403 with one |

| Setting | Default | Meaning |
|---|---|---|
| `DASHBOARD_MCP_TOKEN` | unset | Bearer for machine clients. Set it on anything reachable beyond localhost when login is not enforced. |
| `DASHBOARD_MCP_ALLOWED_HOSTS` | `dashboard:3000,localhost:3000,127.0.0.1:3000,localhost,127.0.0.1` | Host header allowlist (DNS-rebinding guard). Add the public host name when clients reach the endpoint through one. |

`GET /api/mcp-dashboard/_meta/ping` is a token probe: it answers `auth: open` when no token is set, `auth: ok` for the right bearer, 401 or 403 otherwise. The MCP endpoint itself answers 404 `feature_disabled` while the Dashboard MCP server switch is off (Settings > Features); the probe stays open.

## Related

- `security.md` for what is encrypted and how tool calls are gated.
- `api-reference.md` for the `/api/knowledge`, `/api/assistant` and `/api/mcp-dashboard` routes.
- `archive/integrations-mcp-qdrant.md` holds retired, host-specific integration notes. Do not follow it.
