# MCP-Native Workers — Pattern Spec

**Status:** Design ready — 2026-04-26
**Companion to:** `docs/specs/agent-vault-implementation.md` (auth model — scope tokens gate `allowed_mcps`), `docs/specs/execution-contract-design.md` (the `allowed_mcps` field on the contract is the operative allow-list).
**First implementation:** Whisper transcriber (I1 tile) — see §8.
**Audience:** the engineer authoring the I1 tile and any subsequent worker tile (image-gen, OCR, embeddings, etc.).

This spec locks the contract that AGD-managed worker containers follow so a single worker ships once and serves three callers — UI drag-drop, Pydantic agent tool, n8n workflow node — without per-caller glue.

---

## 0. Why this spec exists

The transcriber is the first AGD-managed worker. Without a pattern, each worker would invent its own input/output shape, its own auth, its own UI surface, and its own caller integrations. Image-gen, OCR, embeddings, and every custom operator-built worker would diverge. This spec locks the contract while only one worker exists; everything that follows inherits it for free.

The pattern is short:

- **One server per worker** — exposes an MCP server over streamable HTTP transport.
- **Three callers, one tool surface** — Pydantic agents call MCP natively, n8n calls MCP via its MCP node, the AGD UI calls a thin REST shim that delegates to the same MCP server.
- **Two output shapes** — synchronous JSON return for agents (inline, ≤256KB), job artifacts on disk for humans and large payloads.
- **Auth via Vault** — workers don't authenticate callers; AGD's Vault scope tokens gate which agents and which sessions can invoke which MCP tools.
- **Self-registration** — workers register their tool list with AGD's N catalog at deploy time via an `agd:mcp_register` post-deploy hook.

---

## 1. Transport: streamable HTTP

Every AGD worker MCP server uses the **streamable HTTP transport** (the post-SSE MCP standard). Stdio transport is for local-process MCP servers (operator dev boxes); for AGD-managed workers it has to be HTTP so n8n, the AGD process, and browser-side clients can all reach it over the docker network.

- Each worker exposes `:NNNN/mcp` for the MCP transport endpoint.
- Each worker also exposes `:NNNN/.well-known/mcp.json` returning `{name, version, tools: [...], rest_shim?: "..."}`. AGD reads this at deploy time to populate the N catalog.

Workers may additionally expose REST endpoints for the UI shim (`POST /upload`, `GET /jobs/{id}`); these are not part of MCP and are documented per worker.

---

## 2. The three callers

### 2a. Pydantic agent (MCP synchronous)

Pydantic AI's MCP integration registers the worker's tools as `@agent.tool` functions automatically. Agent code calls them like any other tool:

```python
result = await transcribe_file(path="/data/audio/meeting.mp3")
# result is the JSON return value defined by the worker
```

The agent's Execution Contract `allowed_mcps` field gates whether the worker is reachable at all (per `docs/specs/execution-contract-design.md` §4). If the worker's MCP slug isn't in `allowed_mcps`, the tool is not registered with the agent — it is invisible, not 403'd. The Vault scope token does not need a service entry for this; in-MCP calls are AGD-internal, not external egress.

### 2b. n8n workflow node (MCP via n8n's MCP node)

n8n's MCP node connects to a configured MCP server URL and exposes its tools as workflow steps. The AGD-side wiring:

- AGD's L tile install creates an n8n credential record pointing at `http://<worker-host>:<port>/mcp` (using the n8n credential mirror that already exists).
- n8n flows reference the credential by name. Operators drag the MCP node into a flow, pick the worker, pick the tool, wire inputs from upstream nodes.
- For workers that produce large outputs, the agent path's 256KB inline threshold (§3) applies — n8n receives `{job_id, artifact_url}` for large jobs and a downstream HTTP Request node fetches the artifact.

For v1, AGD ships **n8n flow templates** (`infra/n8n-templates/<worker>.json`) demonstrating common patterns. A real custom n8n node (TypeScript, registered with AGD's n8n-credential-mirror) is a v2 polish item.

### 2c. AGD UI (REST shim or browser MCP client)

Browser-side MCP clients are nascent; for v1 the UI calls a small REST shim each worker exposes (`POST /upload`, `GET /jobs/{id}`, `DELETE /jobs/{id}`). The shim is thin: it accepts a multipart upload, writes to the worker's input volume, internally invokes the same MCP tool the agent path uses, and returns the job result.

The UI surface is a paired pattern across all workers (§4):

- **Input side** — drag-drop zone, file picker, or form (per worker).
- **Output side** — completed jobs list with artifacts, inline preview, download buttons, "Save as ..." routing actions.

The output panel component is **parameterized by worker tile metadata** — one component, every worker. Worker tile JSON declares its artifact MIME types and preview hints; the panel renders accordingly.

---

## 3. Output shapes

### 3a. Synchronous JSON return (agent path)

Every MCP tool returns a structured JSON response. Inline. The agent reasons over the response and decides what to do. Schema is per-tool, declared in the `/.well-known/mcp.json` tool description.

**Hard threshold: 256KB inline.** When a tool's natural output would exceed 256KB serialized JSON, the tool returns instead:

```json
{
  "job_id": "job-2026-04-26-abc123",
  "artifact_url": "http://worker:7860/jobs/job-2026-04-26-abc123/output.json",
  "size_bytes": 524288,
  "mime": "application/json",
  "_truncated": true
}
```

The agent makes a follow-up tool call (`fetch_artifact(url=...)`) to retrieve the full output. This keeps agent context windows predictable and tool-call latency bounded.

256KB covers ~95% of realistic tool outputs (a 2-hour podcast transcript, a 5MP image's metadata, a 1000-row OCR result). Workers tune the threshold per-tool only if they have measured reason; the default sticks.

### 3b. Job artifacts on disk

Every worker writes its full output(s) to its output volume regardless of inline/threshold path. The job-artifact contract:

```
GET /jobs/{id}
```

```json
{
  "job_id": "job-2026-04-26-abc123",
  "status": "queued | running | done | failed | cancelled",
  "created_at": "2026-04-26T14:32:00Z",
  "completed_at": "2026-04-26T14:33:45Z",
  "caller_context": {
    "caller": "ui | agent | n8n",
    "agent_run_id": "run-...",
    "session_id": "..."
  },
  "artifacts": [
    { "name": "transcript.md",   "mime": "text/markdown",    "size_bytes": 12042, "url": "..." },
    { "name": "transcript.srt",  "mime": "application/x-subrip", "size_bytes": 8910, "url": "..." },
    { "name": "transcript.json", "mime": "application/json", "size_bytes": 50132, "url": "..." }
  ],
  "error": null
}
```

The UI output panel reads this. n8n flows handling large outputs read this. Agents fall back to this on the 256KB-overflow path.

`caller_context` is opaque metadata the worker echoes back unchanged — set by the caller at job submission, useful for downstream filtering ("show me all jobs from agent run X").

---

## 4. The standardized output panel

One UI component, every worker. Lives at `frontend/js/components/job-output-panel.js`.

Inputs:
- Worker tile JSON (declares preview hints — `previewable: ["text/markdown"]`, `gallery: ["image/png", "image/jpeg"]`, `download_only: ["application/octet-stream"]`).
- Job list endpoint (`GET /api/workers/<slug>/jobs`).

Renders:
- One row per job, sorted newest-first.
- Status badge, elapsed time, model used (if reported in `caller_context`), caller chip (UI / agent / n8n).
- Expandable: artifact list, inline preview for previewable MIME types, download buttons for non-previewable, routing actions (per §6).

This panel ships with the I1 (Whisper) tile and is reused verbatim by every subsequent worker. New worker = no new UI code beyond the input side.

---

## 5. Self-registration on deploy

Workers register themselves with AGD's N catalog at deploy time.

The L tile JSON declares:

```json
"post_deploy_hooks": ["agd:mcp_register"]
```

When the container is healthy (`GET /healthz` returns 200), AGD's container manager fires the hook. The hook:

1. `GET http://<container>:<port>/.well-known/mcp.json` — fetches the worker's tool list and metadata.
2. Inserts/updates a row in the N catalog (`data/mcp-registry.json` or the equivalent table) with the worker's slug, version, tool list, transport URL.
3. Mints an n8n credential record pointing at the worker (`<slug>-mcp` credential, type "MCP server", URL `http://<container>:<port>/mcp`).
4. Reloads any AGD agents whose `allowed_mcps` references the worker's slug — the new tools become callable on the agent's next run.

Operator unaware. Tile install → worker callable across UI, agents, n8n, in one step.

The hook itself is implemented in `backend/modules/docker_mgr/post_deploy_hooks.py:agd_mcp_register()`. The `post_deploy_hooks` engine extension shipping in S2.8 is the prerequisite — same engine handles `agd:vault_bootstrap` and `agd:mcp_register`.

---

## 6. Output routing — reserved hook, not built v1

Workers emit a `job_done` event when a job completes:

```
POST http://agd:8000/api/workers/events
{
  "worker_slug": "whisper",
  "job_id": "...",
  "status": "done",
  "artifacts": [...],
  "caller_context": {...}
}
```

For v1, AGD's event handler logs the event and updates the UI's live job list. Nothing else.

For v2 (its own future spec, not built now), an **output router** subscribes to these events and executes operator-configured destinations:

- "Every transcript longer than 5 min, push to Knowledge → Meetings collection."
- "Every image-gen result tagged `cantique`, copy to `Cantique/Approved Assets/`."
- "Every OCR result with confidence < 0.9, queue for human review."

Reserving the event hook in v1 means the router is additive — no worker contract change when it ships. Workers don't know about routing; they emit events.

---

## 7. Auth model

Workers do not authenticate callers themselves. The auth happens at AGD's edges:

- **Agents** are gated by `allowed_mcps` on the Execution Contract. A worker's tools are not registered with an agent whose contract doesn't allow it. There is no in-band 403; the tools are simply absent.
- **n8n** flows authenticate via the n8n credential record AGD creates at deploy time. The credential is opaque to the flow author; AGD revokes it via the n8n credential mirror if a worker is uninstalled.
- **UI** sessions are authenticated by AGD's existing dashboard session cookie. The REST shim runs inside AGD's process, so the session check happens at the FastAPI dependency layer like every other UI route.

Workers run on AGD's private docker network and are not exposed to the host. If an operator publishes a worker port to the host, that's a misconfiguration; document it but don't defend against it from the worker code.

This is materially simpler than per-worker auth and matches the Vault egress model exactly: AGD holds the gates, downstream services trust their callers reached them through the gates.

---

## 8. The first worker — Whisper transcriber (I1 reference implementation)

The transcriber is the canonical worker. Future workers copy its shape.

### 8a. Container

- Built from `private-monorepo/prototypes/whisper-transcriber/`.
- `faster-whisper` large-v3, VAD-filtered.
- Adds a small Python MCP server (FastAPI + the MCP Python SDK) wrapping the existing `transcribe.py`.

### 8b. MCP tools exposed

| Tool | Inputs | Synchronous return shape | Artifacts |
|---|---|---|---|
| `transcribe_file` | `{path: str, language?: str, model?: str}` | `{language, duration, segments: [{start, end, text, speaker?}], full_text}` (≤256KB inline; else `{job_id, artifact_url}`) | `transcript.md`, `transcript.srt`, `transcript.json` |
| `list_jobs` | `{since?: datetime, limit?: int}` | `[{job_id, status, created_at, completed_at}]` | n/a |
| `cancel_job` | `{job_id: str}` | `{ok: bool}` | n/a |
| `fetch_artifact` | `{url: str}` | streamed file content (the 256KB-overflow companion) | n/a |

### 8c. REST shim (UI path)

- `POST /upload` — multipart, returns `{job_id}`. Internally calls `transcribe_file` with the uploaded path.
- `GET /jobs/{id}` — the standardized job-artifact contract from §3b.
- `DELETE /jobs/{id}` — cancel.
- `GET /jobs` — list.

### 8d. Tile JSON

Lives at `data/templates/whisper-transcriber.json`. Declares:

- Image, ports (`7860/mcp`, `7860/upload`), volumes (input, output).
- `post_deploy_hooks: ["agd:mcp_register"]`.
- Tile metadata for the standardized output panel: `previewable: ["text/markdown"]`, `download: ["application/x-subrip", "application/json"]`.
- Form fields: model size dropdown (large-v3 default), language hint optional, max file size (default 500MB).

### 8e. n8n flow templates

Two ship in `infra/n8n-templates/`:

- `transcribe-from-webhook.json` — webhook receives audio URL → transcribe → branch on duration → notify.
- `transcribe-and-route-to-knowledge.json` — folder-watcher → transcribe → push to Knowledge collection.

---

## 9. Files

### 9a. New (this spec)

- `docs/specs/mcp-native-workers.md` — this file.
- `data/templates/whisper-transcriber.json` — first worker tile.
- `frontend/js/components/job-output-panel.js` — the standardized output panel.
- `backend/modules/workers/__init__.py` — package marker.
- `backend/modules/workers/registry.py` — N catalog: read/write `data/mcp-registry.json`, list installed workers, register/unregister.
- `backend/modules/workers/router.py` — `/api/workers/*` endpoints (job list aggregator, event ingestion).
- `backend/modules/docker_mgr/post_deploy_hooks/agd_mcp_register.py` — the hook implementation.
- `infra/n8n-templates/transcribe-from-webhook.json`, `infra/n8n-templates/transcribe-and-route-to-knowledge.json` — n8n flow templates.
- Whisper container's MCP server code (in the prototype repo or a dedicated subdir).

### 9b. Modified

- `backend/modules/docker_mgr/post_deploy_hooks/__init__.py` — register the new hook alongside `agd:vault_bootstrap` (S2.8).
- `frontend/js/views/transcribe.js` (or `notes.js` if merged surface) — wires the input drop zone to `POST /upload`, embeds the `job-output-panel.js` component.
- `backend/modules/assistant/bindings/resolver.py` — when a contract's `allowed_mcps` includes a registered worker slug, resolve to the worker's MCP transport URL for Pydantic AI tool registration.

---

## 10. What this spec deliberately does NOT cover

- **Output routing engine.** §6 reserves the hook; the engine + UI is its own future spec.
- **MCP tool implementation inside workers.** Each worker maintainer writes their tools; the spec only defines the contract (transport, return shapes, artifact shape).
- **Streaming results mid-job.** Workers may stream MCP responses for long-running tools eventually; defer until a real worker needs it.
- **Cross-worker composition.** "Transcribe → summarize → embed" as one tool — out of scope. That's the M-canvas / agent-flow layer's job; workers stay single-purpose.
- **Worker authentication of upstream services.** A worker that itself calls api.openai.com (e.g., a paraphrase worker) goes through Vault egress like any other agent — the worker container gets `HTTP_PROXY` injected at deploy time. Same model, no new spec content.
- **Browser-native MCP clients.** Once mature, the UI may speak MCP directly and the REST shim becomes optional. v1 ships the shim; the worker contract supports both paths.

---

## 11. Success criteria

After this spec ships and the I1 tile lands:

1. Operator clicks Install on the Whisper tile → container deploys → `agd:mcp_register` fires → tile is callable from UI / agent / n8n in one step, no manual config.
2. An agent with `allowed_mcps: ["whisper"]` calls `transcribe_file()` and receives the JSON segments inline (or `{job_id, artifact_url}` for >256KB outputs).
3. The output panel renders the transcriber's jobs with markdown preview + download buttons. **The same panel component renders a hypothetical second worker's outputs without code changes.** This is the load-bearing test of the pattern; if it fails, the contract is wrong.
4. An n8n flow imports the `transcribe-from-webhook.json` template and runs end-to-end without manual MCP setup.

The third criterion is the one that proves this is a pattern and not a one-off — measure it the day the second worker (image-gen, likely) ships.

---

## 12. Sequencing

This spec depends on:

- **S2.8** — `post_deploy_hooks` engine extension (prerequisite for `agd:mcp_register`). Lands in Sprint 2.
- **S2.4** — Execution Contract `allowed_mcps` field (prerequisite for agent-side gating). Lands in Sprint 2.
- **D1** — agent bindings resolver (prerequisite for narrowing `allowed_mcps` per run). Already shipped.

This spec unblocks:

- **I1** — Whisper transcriber tile authoring.
- **Output routing engine** (future spec, P3).
- **Every subsequent worker tile** — image-gen, OCR, embeddings, custom.

Sequence: ship S2.4 + S2.8 → ship the I1 tile against this spec → measure success criterion #3 when the second worker lands → revise this spec if the contract didn't hold.
