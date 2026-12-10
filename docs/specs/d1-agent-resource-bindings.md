---
title: D1 — Agent resource bindings
version: 0.1
updated: 2026-04-25
status: ready
owner: agd-architect
plan_refs:
  - docs/notes-2026-04-25.md §D1
  - docs/notes-2026-04-25.md §K1, §K4 (consume bindings as the "tools available" surface)
  - docs/notes-2026-04-25.md §M2, §M3, §M4 (per-flow override hook)
  - docs/notes-2026-04-25.md §H4 (per-node model pin uses the same override pattern)
depends_on:
  - docs/specs/f-secrets-architecture.md (F-spec — Vault as broker, no raw secrets)
  - docs/specs/c3-baseline-instructions.md (baseline injection precedent)
defers:
  - C1 tenancy model (hook only)
  - C4 guardrails framework (action gates layer on top of bindings)
---

## 1. Problem

Today an agent in `data/agents/<slug>.py` (Pydantic) gets at the resources it needs by **hardcoding URLs and reading `os.environ`**. The `vault` template even shows the user how to read raw `AGD_VAULT_TOKEN` from the environment (`backend/modules/agents/builder.py:51-80`). That worked when "an agent" meant "a single Python file the maintainer wrote yesterday." It does not work for:

- **K1 / K4**: the wizard's "Tools available" stage cannot enumerate what the agent has — there is no declarative list to enumerate.
- **M2 / M4**: a flow node cannot scope or override an agent's resources without forking the file. There is no canonical place to diff against.
- **F-spec**: the current `vault` template literally prints the path that F3 says must not exist — the agent process holding a long-lived bearer that proves it can read every credential in the vault. With bindings, the runner mints scoped, short-lived tokens at spawn.
- **C1 tenancy**: there is no per-agent allow-list to fan-out queries against, so per-tenant knowledge isolation cannot be enforced for agents.

The fix is a declarative **bindings** block on the agent definition that names every external resource the agent is allowed to touch, plus a runner that resolves those bindings into concrete handles before the subprocess starts.

## 2. Options considered

### Option A — Free-form `env` dict on the agent definition
Each agent declares `env: {VAR: $REF}`; runner resolves and injects. This is what the existing `vault` template already does informally.

- **Pros:** zero migration; mirrors `docker run -e`; very flexible.
- **Cons:** undeclared semantics. The runner cannot tell whether `PG_DSN` is a database the user can swap, a secret to mint a token for, or just a string. K4's tool picker has nothing typed to render. F3 fails: raw secret values land in `env` and therefore in `/proc/<pid>/environ`. Rejected.

### Option B — Typed bindings dict by category (databases / containers / secrets / mcps / knowledge)
Five named categories on the agent definition, each a list of typed entries (`{ref, alias, …category-specific flags…}`). Runner has a category-specific resolver per type.

- **Pros:** K4 gets a typed schema to render against. Resolver knows when to mint a Vault token vs assemble a connection string vs filter a knowledge fan-out. F3 holds: secrets resolve to `SecretValue` (per F-spec §5.1) and are unwrapped at the single network-call site inside the runner, never put into the subprocess env. Aligns with how Pydantic AI's own dependency injection works (`Agent[Deps]`).
- **Cons:** five-category vocabulary is opinionated. New resource types require a new category (acceptable — adding a category is a one-day refactor, and the five we have cover the plan-document use cases).

### Option C — Generic typed entries (`{kind, ref, …}`)
A single flat list `bindings: [{kind: 'database', ref: '...', alias: '...'}, ...]`.

- **Pros:** trivially extensible to new kinds without schema bumps.
- **Cons:** loses the "what categories does this agent depend on at all?" affordance the wizard needs (it would have to scan and group). The five-category form costs nothing extra and reads better in YAML. Rejected for the canonical schema; we keep this shape **internally** in the resolver's output (§4.3) because the runner doesn't care about categories, only resolved handles.

**Decision: Option B**, with the resolver flattening to Option C internally.

The constraint that decided it: the K4 wizard explicitly walks the user category-by-category ("Databases" stage, "Knowledge" stage, …). If the schema is a flat list, the wizard does grouping itself, which means the schema is implicitly typed anyway. Make the type explicit.

## 3. Bindings schema

### 3.1 YAML shape on the agent definition

Lives at `data/agents/<slug>.yaml` alongside (eventually replacing) the current `<slug>.py` storage. See §6 for the migration story; until §6 lands the bindings block is read from a sidecar `<slug>.bindings.yaml`.

```yaml
# data/agents/triage.yaml
name: triage
description: Triage failed n8n executions and draft Slack updates.
runtime: pydantic                      # 'pydantic' | 'claude-code' (claude-code = future, see Q4)
entrypoint: triage.py                  # for runtime=pydantic; for claude-code: .claude/agents/triage.md
model:
  provider: anthropic
  id: claude-sonnet-4-5
  # H4 hook: flow nodes (M4) may override at the per-flow level.

bindings:
  databases:
    - alias: ops_db                    # how the agent code references it
      container_id: 7c3f1a…            # docker_mgr container (see §3.2.1)
      secret_ref: $OPS_DB_PASSWORD     # chained binding — see §10 Q1
      database: ageniusdesk_ops        # logical DB inside that container
      read_only: true                  # default true; explicit flag to allow writes (see §7.3)

  containers:
    - alias: n8n_prod
      container_id: 9a02b9…
      allow:                           # explicit verb allow-list
        - inspect
        - logs
        - restart
        # destroy is NOT in the default allow-list (see §7.2)

  secrets:
    - alias: SLACK_TOKEN               # name the agent uses
      ref: $SLACK_BOT_TOKEN            # F-spec resolution; flows through Vault broker (§4.2)
      scope: write:chat                # opaque hint forwarded to Vault for token-mint scoping

  mcps:
    - alias: legacy_kb
      slug: legacy-knowledge             # registered MCP server slug (per E1)
      tools:                           # optional explicit tool allow-list; null = all tools the MCP exposes
        - search_notes
        - get_note

  knowledge:
    - alias: house_runbooks
      source_id: 14                    # knowledge_sources.id
      mode: read                       # 'read' (default) | 'read_write' (future, behind flag)
```

### 3.2 Per-binding-type field reference

#### 3.2.1 `databases[]`
| Field | Required | Notes |
|---|---|---|
| `alias` | yes | Identifier the agent uses internally. Must match `^[a-z][a-z0-9_]{0,31}$`. |
| `container_id` | yes | A `docker_mgr` container id (full sha or 12-char prefix). The picker (§5) filters the live container list to images recognised as databases (`postgres`, `mysql`, `mariadb`, `mongo`, `qdrant`, `redis`, `chroma`, `weaviate`). |
| `secret_ref` | conditional | A `$NAME` reference for the connection password. The picker auto-attaches it (§10 Q1) or — when sniffing misses — forces an explicit choice (§5.4). May be `null` only when the operator deliberately picked "Skip — no auth" in the picker; the resolver then assembles a passwordless DSN. |
| `database` | no | Logical DB name within the container (`postgres` → `ageniusdesk_ops`). Defaults to a per-image convention (`postgres` for PG, `0` for Redis, etc.). |
| `read_only` | no | Default `true`. When `true`, the resolver assembles a DSN against a read-only role (PG: append `?options=-csession_authorization=ro_user`; Redis: `READONLY` after connect). When `false`, a plain DSN. See §7.3. |

#### 3.2.2 `containers[]`
| Field | Required | Notes |
|---|---|---|
| `alias` | yes | Same constraint as above. |
| `container_id` | yes | Any `docker_mgr` container. |
| `allow` | yes | Subset of `{inspect, logs, restart, recreate, destroy}`. The runner exposes one tool per allowed verb; calling a verb not in the allow-list raises `BindingDenied` (see §7.2). |

#### 3.2.3 `secrets[]`
| Field | Required | Notes |
|---|---|---|
| `alias` | yes | Name the agent uses to fetch (e.g. `SLACK_TOKEN`). |
| `ref` | yes | `$NAME` reference resolvable via F-spec resolution order (§2.4 of F-spec). |
| `scope` | no | Opaque string forwarded as-is in the Vault token-mint request. Vault decides whether the scope is honored. Empty = no scope hint. |

#### 3.2.4 `mcps[]`
| Field | Required | Notes |
|---|---|---|
| `alias` | yes | |
| `slug` | yes | Registered MCP server slug (matches an entry in `config["mcp_servers"][].name`). |
| `tools` | no | Allow-list of tool names exposed by the MCP server. `null` (default) = all tools the server advertises. The runner's MCP client filters at tool-discovery time. |

#### 3.2.5 `knowledge[]`
| Field | Required | Notes |
|---|---|---|
| `alias` | yes | |
| `source_id` | yes | `knowledge_sources.id`. The picker filters by the operator's tenant. |
| `mode` | no | `read` (default) or `read_write`. The latter is gated behind `AGD_KNOWLEDGE_RW_ENABLED=true` (deferred; v1 ignores it). |

### 3.3 Pydantic model

Stub at `backend/modules/assistant/bindings/schema.py` (§9). Sketch:

```python
from typing import Literal
from pydantic import BaseModel, Field, field_validator

ALIAS_RE = r"^[a-z][a-z0-9_]{0,31}$"

class DatabaseBinding(BaseModel):
    alias: str = Field(pattern=ALIAS_RE)
    container_id: str
    secret_ref: str | None  # "$NAME"; None only when picker recorded "Skip — no auth" (§5.4)
    database: str | None = None
    read_only: bool = True

class ContainerBinding(BaseModel):
    alias: str = Field(pattern=ALIAS_RE)
    container_id: str
    allow: list[Literal["inspect", "logs", "restart", "recreate", "destroy"]]

class SecretBinding(BaseModel):
    alias: str = Field(pattern=ALIAS_RE)
    ref: str
    scope: str = ""

class MCPBinding(BaseModel):
    alias: str = Field(pattern=ALIAS_RE)
    slug: str
    tools: list[str] | None = None

class KnowledgeBinding(BaseModel):
    alias: str = Field(pattern=ALIAS_RE)
    source_id: int
    mode: Literal["read", "read_write"] = "read"

class AgentBindings(BaseModel):
    databases: list[DatabaseBinding] = []
    containers: list[ContainerBinding] = []
    secrets: list[SecretBinding] = []
    mcps: list[MCPBinding] = []
    knowledge: list[KnowledgeBinding] = []

    @field_validator("databases", "containers", "secrets", "mcps", "knowledge")
    @classmethod
    def _unique_aliases(cls, v):
        seen = set()
        for b in v:
            if b.alias in seen:
                raise ValueError(f"duplicate alias: {b.alias}")
            seen.add(b.alias)
        return v
```

Aliases are unique **within a category**, not across categories — the runner namespaces them (`db.ops_db`, `secret.SLACK_TOKEN`).

## 4. Runtime injection

The Pydantic runner (`backend/modules/agents/pydantic_runner.py` today; extended via a new resolver module at `backend/modules/assistant/bindings/`) consumes bindings in three phases per spawn.

### 4.1 Phase 1 — Validate & resolve (in dashboard process)

For each binding, the resolver:

1. Fetches the canonical resource record (container metadata, knowledge source row, MCP server row).
2. Asserts the binding is satisfiable **at spawn time** (e.g., container exists and is running). Failures become "stale binding" errors per §10 Q2.
3. Returns a `ResolvedBindings` dict with category-keyed handles. **No secrets, no DSNs, no tokens are in this dict yet.**

```python
ResolvedBindings = {
    "databases":   [{"alias": "ops_db", "container_id": "...", "host": "...", "port": 5432,
                     "image_family": "postgres", "secret_ref": "$OPS_DB_PASSWORD",
                     "database": "ageniusdesk_ops", "read_only": True}, ...],
    "containers":  [{"alias": "n8n_prod", "container_id": "...", "allow": [...]}, ...],
    "secrets":     [{"alias": "SLACK_TOKEN", "ref": "$SLACK_BOT_TOKEN", "scope": "write:chat"}, ...],
    "mcps":        [{"alias": "legacy_kb", "slug": "legacy-knowledge", "url": "...", "tools": [...]}, ...],
    "knowledge":   [{"alias": "house_runbooks", "source_id": 14, "kind": "qdrant",
                     "config": {...}, "mode": "read"}, ...],
}
```

### 4.2 Phase 2 — Mint a runtime grant (the F-spec invariant)

Before the subprocess starts, the dashboard requests a **single short-lived Vault grant** that covers every secret the agent is allowed to touch:

```http
POST /v1/grants
Authorization: Bearer <admin-token-from-data/.vault_admin_token>
Content-Type: application/json

{
  "agent_run_id": "8c3...",
  "ttl_seconds": 1800,
  "secrets": [
    {"alias": "SLACK_TOKEN", "ref": "$SLACK_BOT_TOKEN", "scope": "write:chat"},
    {"alias": "OPS_DB_PASSWORD", "ref": "$OPS_DB_PASSWORD", "scope": ""}
  ]
}

200 →
{
  "grant_token": "eyJ...",          // JWT, agent_run_id + secret allow-list claims
  "expires_at": 1714000000.0,
  "endpoint": "http://vault:14321/v1/grants/{grant_token}/credential"
}
```

The subprocess receives **only**: `AGD_VAULT_GRANT_TOKEN`, `AGD_VAULT_GRANT_URL`, `AGD_AGENT_RUN_ID`. To get a credential the agent code calls:

```python
from agd_runtime import secrets  # tiny shim shipped with the harness
slack = await secrets.get("SLACK_TOKEN")  # GETs $endpoint with alias=SLACK_TOKEN
```

The Vault sidecar:
1. Validates `grant_token`, asserts `alias` is in the grant's allow-list.
2. Resolves the underlying `$NAME` per F-spec §2.4 (with the §4.1 60s in-process cache).
3. Returns the plaintext value.
4. Writes a `grant_audit` row `(grant_token, alias, fetched_at, agent_run_id)` — append-only, no value.

**The F3 invariant holds because:**
- The dashboard process never puts the resolved secret value into the subprocess env, argv, or any DB row. Only `grant_token` (a capability, not a secret) is passed.
- The agent process only ever holds the value in local Python memory after an explicit fetch. The value is not in `os.environ`, not in a file, not in `messages`, not on the WebSocket.
- Grant tokens expire at the run wall-clock cap (default 1800s). After expiry, fetches 401.
- The grant only covers the secret aliases the binding declares. A compromised agent cannot enumerate Vault.

The `grant_token` design is the spec we hand to F-spec-next (the F2 spec calls minted-token storage out of scope for v1 — D1 is the trigger that lands it). New table in `vault.db`:

```sql
CREATE TABLE IF NOT EXISTS grants (
    token         TEXT PRIMARY KEY,           -- jti claim
    agent_run_id  TEXT NOT NULL,
    allow_json    TEXT NOT NULL,              -- JSON: [{alias, ref, scope}, ...]
    issued_at     REAL NOT NULL,
    expires_at    REAL NOT NULL,
    revoked       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_grants_run ON grants(agent_run_id);

CREATE TABLE IF NOT EXISTS grant_audit (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_token   TEXT NOT NULL,
    alias         TEXT NOT NULL,
    agent_run_id  TEXT NOT NULL,
    fetched_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_grant_audit_run ON grant_audit(agent_run_id);
```

Migration: idempotent, mirrors the F-spec `secret_refs` migration pattern. Builder owns the migration in `vault/migrations/002_grants.py`.

### 4.3 Phase 3 — Inject as Pydantic AI deps

For runtimes that support it (`pydantic`), the resolver builds a `Deps` dataclass with typed handles, passed via `Agent.run(prompt, deps=...)`:

```python
@dataclass
class AgdDeps:
    databases: dict[str, "DatabaseHandle"]   # alias -> handle (lazy DSN assembly via secrets.get())
    containers: dict[str, "ContainerHandle"] # alias -> handle (allow-list enforced at call time)
    secrets:    "SecretsClient"              # alias -> .get(alias) async fetch
    knowledge:  "KnowledgeClient"            # alias -> .search(query)
    mcps:       dict[str, "MCPHandle"]       # alias -> handle (tool-list pre-filtered)
```

Backwards compatibility for the existing free-form `agent = Agent(...)` template: the harness exposes `agd` as a module-level global (`from agd_runtime import agd`) carrying the same handles. Existing user code that doesn't import `agd` continues to work; bindings are advisory until the user opts in.

#### 4.3.1 Database handle
Lazy DSN assembly the first time the agent calls `await deps.databases['ops_db'].dsn()`:
- Looks up the binding's `secret_ref`, fetches via `SecretsClient` (Phase 2 grant).
- Assembles `postgres://ageniusdesk:<password>@<host>:<port>/<database>?sslmode=disable` (or appropriate per `image_family`).
- If `read_only=True`, appends image-family-specific read-only options.
- Returns a `SecretValue`-wrapped DSN string. The handle's `.engine()` / `.connect()` helpers unwrap once at the connection-call site.

#### 4.3.2 Container handle
Each allowed verb is a method (`await handle.logs(tail=200)`). At call time the handler re-asserts the verb is in the binding's `allow` list (defense in depth). Calls into existing `backend/modules/docker_mgr/client.py` functions, scoped to the bound `container_id`.

#### 4.3.3 MCP handle
The runner's MCP client (`backend/modules/assistant/mcp_client.py`) is initialized with **only the allow-listed servers** (per E1 scoping). Within each server, tool discovery is filtered to `binding.tools` if non-null. The agent sees a smaller universe than the dashboard knows about.

#### 4.3.4 Knowledge handle
RAG calls fan out across the union of:
- The agent's bound `knowledge[].source_id` set.
- The tenant's `shared_source_ids` (C1 hook; today empty for `tenant=default`).

The `KnowledgeClient.search(query)` helper takes the union, fans out to each backend (per `kind` in `knowledge_sources.kind`), merges results. Sources outside the union are invisible to the agent. This is the C1 fan-out specified in plan §C1.

## 5. Picker UI shape

### 5.1 Where in the layout

**Decision: a right-sidebar drawer on the Agent Lab page**, opened by a "Bindings" button in the agent-mode toolbar, persistent across mode switches but only meaningful in agent mode.

Why drawer over inline panel or tab:
- The current Agent Lab layout (`frontend/js/views/agent-builder.js:122-322`) is a two-pane editor + AI assistant. Adding a third inline pane would crush the editor at typical widths.
- A tab would force a context switch away from the code, defeating the "see your bindings while you write the code that uses them" goal.
- A drawer slides over the AI Assistant pane (re-using the right-side real estate) and dismisses with a click. It stays available without permanently consuming width.

Layout sketch (markdown wireframe):

```
┌─ Agent Lab ────────────────────────────────────────────────────────────┐
│ [n8n Code] [AI Agent]                              [Bindings (3)] [×]  │
│ ┌──────────────────────────────────┐ ┌──────────────────────────────┐ │
│ │                                  │ │ BINDINGS                     │ │
│ │   Monaco editor                  │ │  ┌────────────────────────┐  │ │
│ │   (the user's agent code)        │ │  │ Databases       [+ Add]│  │ │
│ │                                  │ │  │  • ops_db (postgres)   │  │ │
│ │                                  │ │  │    container: pg-prod  │  │ │
│ │                                  │ │  │    secret: $OPS_DB_PW  │  │ │
│ │                                  │ │  │    [edit] [remove]     │  │ │
│ │                                  │ │  └────────────────────────┘  │ │
│ │                                  │ │  ┌────────────────────────┐  │ │
│ │                                  │ │  │ Containers      [+ Add]│  │ │
│ │                                  │ │  │  • n8n_prod            │  │ │
│ │                                  │ │  │    inspect, logs,      │  │ │
│ │                                  │ │  │    restart             │  │ │
│ │                                  │ │  └────────────────────────┘  │ │
│ │                                  │ │  ┌────────────────────────┐  │ │
│ │                                  │ │  │ Secrets         [+ Add]│  │ │
│ │                                  │ │  │  • SLACK_TOKEN         │  │ │
│ │                                  │ │  │    via Infisical       │  │ │
│ │                                  │ │  └────────────────────────┘  │ │
│ │                                  │ │  ┌────────────────────────┐  │ │
│ │                                  │ │  │ MCPs            [+ Add]│  │ │
│ │                                  │ │  │  • legacy_kb             │  │ │
│ │                                  │ │  │    2 of 7 tools        │  │ │
│ │                                  │ │  └────────────────────────┘  │ │
│ │                                  │ │  ┌────────────────────────┐  │ │
│ │                                  │ │  │ Knowledge       [+ Add]│  │ │
│ │                                  │ │  │  • house_runbooks      │  │ │
│ │                                  │ │  │    qdrant              │  │ │
│ │                                  │ │  └────────────────────────┘  │ │
│ │                                  │ │                              │ │
│ │                                  │ │  [Resolve & test bindings]  │ │
│ └──────────────────────────────────┘ └──────────────────────────────┘ │
└─────────────────────────────────────────────────────────────────────────┘
```

The "Bindings (N)" button shows the total count. The "[Resolve & test bindings]" button calls `GET /api/agents/{slug}/resolve` (§6.2) and renders the result inline so the user sees what the runner would see.

### 5.2 Per-category source

| Category | Source | Filter | Empty state |
|---|---|---|---|
| Databases | `GET /api/containers` | `image` matches `^(postgres|mysql|mariadb|mongo|qdrant|redis|chroma|weaviate)(:.*)?$` (whitelist). Picker shows `<service-name> (<image-family>)`. | "No databases found. [Spin one up →]" deep-links to Containers view, `kind=database` filter. |
| Containers | `GET /api/containers` | All running containers. | "No containers managed. [Open Containers →]" |
| Secrets | Union of: `GET /api/admin/secrets` (Local Store), Infisical via `GET /api/admin/infisical/secrets`, Vault refs via `GET /api/vault/refs` | Tab the picker by source so the user knows where the value lives. | "No secrets registered. [Open Secrets →]" |
| MCPs | `GET /api/assistant/mcp/servers` | All registered MCP servers. Picker shows the server's advertised tools so the user can sub-select. | "No MCP servers configured. [Open MCP Servers →]" |
| Knowledge | `GET /api/knowledge/sources` | Filtered by `tenant_id` (today: `default`). | "No knowledge sources. [Open Knowledge →]" |

### 5.3 Picker behavior

Clicking `[+ Add]` opens a small modal scoped to the category. Modal renders the source list (with search), checkboxes, and per-row chained fields (e.g., for databases: a secret-picker dropdown that pre-suggests the matching secret per §10 Q1). Save commits to the agent's `bindings` block via `PUT /api/agents/{slug}` (§6.1).

### 5.4 Sniff-miss fallback (Q1 partner)

The Q1 auto-attach (§10 Q1) covers the deterministic cases (Postgres, MySQL, MariaDB, Mongo, Redis with conventional env-var names). When sniffing yields nothing — examples: a MongoDB container started with a connection-string env var like `MONGO_URI`, a no-auth Qdrant, a custom-built image where the password env is renamed (`PG_PWD`) or read from a mounted secret file — the picker **must not silently skip the secret field**. Instead, the per-row chained secret slot renders an explicit empty state:

```
secret: (none detected)
        [Attach manually ▾]   [Skip — no auth]
        ↳ link: "Open Secrets view to add one"
```

- **Attach manually** opens the standard secret picker modal (Local Store / Infisical / Vault tabs) with no pre-filter. The user picks any `$NAME`.
- **Skip — no auth** marks the binding `secret_ref: null` and the resolver assembles a passwordless DSN at spawn (`postgres://user@host:5432/db`). Database handles surface a yellow chip in the bindings drawer noting "no auth attached" so the choice is visible.
- The link to the Secrets view is for the case where the operator hasn't created the secret yet — round-trip out, create, come back, refresh the picker.

Why explicit-and-loud rather than silent-skip: a missing secret on a database binding is the #1 source of "why won't my agent connect" support tickets. Forcing a deliberate three-way choice (attach / skip / go-create) makes the operator's intent legible in the binding YAML and removes the "I thought it auto-detected" failure mode.

Schema impact: `DatabaseBinding.secret_ref` (§3.3) becomes `str | None` (was `str`). Resolver branches on `None` → passwordless DSN; on missing-but-required → `BindingResolveError`.

## 6. API surface

### 6.1 Extend existing agent endpoints

Today: `GET /api/agents/builder/files/{name}` and `POST /api/agents/builder/files/{name}` handle `.py` content only (`backend/modules/agents/router.py:307-329`).

Add:

| Method + path | Purpose |
|---|---|
| `GET /api/agents/{slug}` | Returns `{slug, name, description, runtime, model, code, bindings}` — the canonical agent definition merged from `<slug>.py` + `<slug>.bindings.yaml`. |
| `PUT /api/agents/{slug}` | Replaces the agent definition. Body is the same shape; the handler splits code → `<slug>.py` and bindings → `<slug>.bindings.yaml`. Validates the bindings dict against `AgentBindings` (§3.3); 422 on invalid. |
| `GET /api/agents/{slug}/bindings` | Convenience: returns just the bindings dict. |
| `PUT /api/agents/{slug}/bindings` | Convenience: replaces just the bindings dict. |

Existing `/api/agents/builder/files/...` endpoints stay for backwards compat; they continue to read/write the `.py` only. The new `/api/agents/{slug}` endpoints are the going-forward surface.

### 6.2 Debug resolve endpoint

```
GET /api/agents/{slug}/resolve?flow_id=<optional>&node_id=<optional>
```

Returns the runner's resolved view **without spawning the agent**:

```jsonc
{
  "agent": {"slug": "triage", "runtime": "pydantic", "model": {...}},
  "canonical_bindings": { "databases": [...], "containers": [...], ... },
  "overrides": {                       // present when flow_id+node_id supplied
    "source": "flow:morning-triage:node:abc123",
    "diff": { "model": {...}, "bindings": {"secrets": {"add": [...], "remove": [...]}} }
  },
  "resolved": {                        // §4.1 ResolvedBindings shape, secret values masked
    "databases": [
      {"alias": "ops_db", "host": "10.99.0.45", "port": 5432, "secret_ref": "$OPS_DB_PASSWORD",
       "secret_resolves": true, "container_status": "running", "read_only": true}
    ],
    "containers": [...],
    "secrets":    [{"alias": "SLACK_TOKEN", "ref": "$SLACK_BOT_TOKEN", "resolves": true}],
    "mcps":       [{"alias": "legacy_kb", "url": "https://...", "tools_visible": 2, "tools_total": 7}],
    "knowledge":  [{"alias": "house_runbooks", "source_id": 14, "kind": "qdrant", "reachable": true}]
  },
  "warnings": [
    {"level": "warning", "binding": "containers.n8n_prod", "issue": "container_not_running"}
  ]
}
```

`secret_resolves` is a boolean: true = the resolver successfully called `_resolve_secret_ref` and got non-empty. The value itself never appears.

`flow_id` + `node_id` are M4 hooks. Until M4 ships they 404.

This endpoint is read-only and **never** mints a Vault grant. Pre-flight validation only.

## 7. Security boundaries

### 7.1 F-spec invariant — no raw secret values in the agent definition or runner env
- The agent definition stores `$NAME` references only. Lint enforces no value-shaped strings.
- The Phase-2 grant (§4.2) is the only mechanism by which secret plaintext reaches the agent process. The grant is a capability, not the value.
- The `/api/agents/{slug}/resolve` debug endpoint never returns plaintext.
- The §5.3 F-spec security-boundary unit test is extended to cover the D1 surfaces:
  - `tests/test_secrets_security_boundary.py` adds a fixture that creates an agent with `secrets: [{alias: TEST, ref: $AGD_TEST_LOCAL}]`, calls `/api/agents/triage/resolve`, asserts the canary value never appears in the response, the grant table, the run record, or any WebSocket event.

### 7.2 Container binding — verb allow-list is enforced at call time
- `destroy` is **never in the default allow-list**. The picker requires the operator to tick it explicitly, with a confirm dialog: *"Allowing 'destroy' lets this agent delete the container. Continue?"*.
- The runner's `ContainerHandle.<verb>()` re-checks `binding.allow` at every invocation (defense in depth — even if the agent process is compromised, calls outside the list raise `BindingDenied` and are recorded as failed steps).

### 7.3 Database binding — read-only by default
- `read_only` defaults to `true`. Picker requires explicit toggle to allow writes; toggle text: *"Allow this agent to write/delete data in this database."*
- For Postgres / MySQL / MariaDB: the resolver assembles a DSN against a read-only role (`agd_ro_<container>`). The picker asserts the role exists at bind-time and surfaces a "this database has no read-only role; create one or allow writes" warning if not.
- For Redis: `READONLY` after connect; for Mongo: connection-string `readPreference=primary` + role enforcement out of scope, surface a warning.
- Edge case: if the operator never created a read-only role and toggles `read_only=true` anyway, the resolver fails closed at spawn (`BindingResolveError: read_only requested but no ro role found on <container>`). Better to fail loudly than silently use the write-capable role.

### 7.4 No execution from a binding error
If the resolver raises during Phase 1 or Phase 2, the runner records the failure as `agent_runs.status='failed'` with `error="binding_resolve: <details>"` and never spawns the subprocess. UI shows the failure inline in the Agent Lab run output.

## 8. Per-instance overrides (M4 hook)

Per plan §M4, flow nodes (M2 canvas) may override the agent's bindings for a single flow's invocation, **without mutating the canonical agent definition**.

### 8.1 Storage

Overrides live on the flow node, not the agent. Flows are stored at `data/agent-flows/<slug>.yaml` (per §M2). A flow node references an agent and carries its diff:

```yaml
# data/agent-flows/morning-triage.yaml
nodes:
  - id: abc123
    agent: triage
    overrides:
      model:
        id: claude-haiku-4-5            # cheaper for this flow
      bindings:
        secrets:
          add:
            - alias: PAGERDUTY_TOKEN
              ref: $PD_BOT_TOKEN
              scope: write:incident
          remove: []                    # alias-keyed remove
        containers:
          remove: ["n8n_prod"]          # this flow's variant has no container access
        databases: {add: [], remove: []}
        mcps:      {add: [], remove: []}
        knowledge: {add: [], remove: []}
```

The diff vocabulary is **add / remove**, alias-keyed within a category. There is no "modify" — to change a binding you remove the old alias and add the new one. This keeps the merge deterministic and avoids "what does it mean to override `read_only`?" arguments.

### 8.2 Merge contract

`MergedBindings = canonical + diff`, where:
- `add`: each entry is appended to the category list. If the alias already exists in canonical, the override's entry **replaces** it (so "modify" is expressible as remove-and-add or just add-with-same-alias).
- `remove`: each alias-string is dropped from the canonical list before adds are applied.
- Duplicate-alias check (§3.3) runs against the merged list — flow editors get a 422 if the merge is ill-formed.

The merge function lives at `backend/modules/assistant/bindings/merge.py` (stub, §9). Pure function, testable without spawning anything.

### 8.3 Resolution at spawn time

When the runner is invoked from a flow context:
1. Load canonical agent definition.
2. Load flow node's `overrides`.
3. Compute `merged = merge(canonical, overrides)`.
4. Run §4 phases against `merged`.

Single-agent (non-flow) invocations skip the merge — `overrides = {}`.

### 8.4 Compiled view (M4's drawer)

The `GET /api/agents/{slug}/resolve?flow_id=X&node_id=Y` endpoint (§6.2) returns canonical + overrides + merged. M4's "Compiled" drawer panel renders this directly.

D1 ships **only** the merge contract and the resolve endpoint's flow_id+node_id parameters. The drawer UI itself is M4's work.

## 9. Files agd-builder will edit

### 9.1 New files (stubs ship in this PR)
- `backend/modules/assistant/bindings/__init__.py` — package marker, re-exports `AgentBindings`, `resolve_bindings`, `merge_bindings`.
- `backend/modules/assistant/bindings/schema.py` — Pydantic models per §3.3.
- `backend/modules/assistant/bindings/resolver.py` — `resolve_bindings(agent_slug, *, flow_id=None, node_id=None) -> ResolvedBindings`. TODO comments per binding type.
- `backend/modules/assistant/bindings/merge.py` — `merge_bindings(canonical: AgentBindings, overrides: dict) -> AgentBindings`. Pure function.
- `backend/modules/assistant/bindings/grant.py` — `mint_grant(secrets: list[SecretBinding], *, ttl_seconds: int, agent_run_id: str) -> dict` — calls Vault `POST /v1/grants`.
- `vault/migrations/002_grants.py` — `grants` + `grant_audit` tables per §4.2.
- `data/agents/<existing>.bindings.yaml` — empty `{}` files written on first read of each existing agent (migration §6).

### 9.2 Modified files
- `backend/modules/agents/router.py` — add `GET/PUT /api/agents/{slug}`, `GET/PUT /api/agents/{slug}/bindings`, `GET /api/agents/{slug}/resolve`. Existing routes untouched.
- `backend/modules/agents/builder.py` — `_get_env()` no longer copies all of `os.environ`; instead emits only `AGD_VAULT_GRANT_TOKEN`, `AGD_VAULT_GRANT_URL`, `AGD_AGENT_RUN_ID`, `PATH`, `PYTHONUNBUFFERED`. Harness wraps user code with the `agd_runtime` shim that exposes `agd.{databases,containers,secrets,mcps,knowledge}`.
- `backend/modules/agents/pydantic_runner.py` — accept a `bindings` arg on `AgentRunner.run()`; default `None` (legacy unchanged).
- `vault/main.py` — add `POST /v1/grants`, `GET /v1/grants/{token}/credential?alias=NAME`, `DELETE /v1/grants/{token}`. Calls `_migrate_grants` in `lifespan`.
- `frontend/js/views/agent-builder.js` — add Bindings drawer + button. Visual-only stubs ship in this PR.
- `tests/test_secrets_security_boundary.py` — extend with the §7.1 D1 surface checks.

### 9.3 New runtime shim (agent-side)
- `backend/modules/agents/runtime/agd_runtime/__init__.py` — re-exports.
- `backend/modules/agents/runtime/agd_runtime/secrets.py` — `async def get(alias) -> str` that GETs the Vault grant endpoint. Wraps the response in `SecretValue` (per F-spec §5.1).
- `backend/modules/agents/runtime/agd_runtime/databases.py` — `DatabaseHandle` class with lazy DSN assembly.
- `backend/modules/agents/runtime/agd_runtime/containers.py` — `ContainerHandle` with verb methods.
- `backend/modules/agents/runtime/agd_runtime/knowledge.py` — `KnowledgeClient.search(query)` fan-out.
- `backend/modules/agents/runtime/agd_runtime/mcps.py` — `MCPHandle` over the existing mcp_client.

The shim is mounted at the harness's import path (added to `sys.path` in `_build_harness`).

## 10. Open questions (with recommendations)

### Q1. Chained bindings — auto-attach the secret when picking a database?

**Recommendation: auto-attach with explicit override.**

When the picker adds a database binding, it inspects the container's labels / env (`docker_mgr/client.py:inspect`) for the conventional password env var (`POSTGRES_PASSWORD`, `MYSQL_ROOT_PASSWORD`, `MONGO_INITDB_ROOT_PASSWORD`, `REDIS_PASSWORD`). It then looks for a matching `$NAME` reference in the union of secret stores — if found, pre-selects it; if not, opens the secret picker pre-filtered to that name and offers to "Create new secret pointing at the container's password env."

The user can override the auto-pick at any time. The chained binding is shown as a sub-row under the database in the bindings drawer.

**When sniffing returns nothing** (custom images with renamed env vars, MongoDB URI-style connections, no-auth Qdrant), the picker falls into the §5.4 explicit-choice flow: the secret slot renders "No secret detected" with three options — Attach manually / Skip — no auth / link out to the Secrets view. Never silently drops the field.

The constraint that decided it: the alternative ("require explicit selection") makes the happy path two clicks instead of one for a chain that is essentially deterministic ("you picked the Postgres container, you obviously need its password"). Auto-attach with override is what every other RDBMS UI does (DBeaver, TablePlus). Manual mode is a footgun for new users.

### Q2. Stale bindings — pre-flight warning vs run-time error vs both?

**Recommendation: both, gated by spawn time.**

- **Pre-flight (lab editor):** the bindings drawer renders a yellow chip on any binding whose underlying resource is missing or unhealthy (container not running, knowledge source disabled, MCP server unreachable). **v1 refresh model: on agent-builder load + on every save.** No WebSocket subscription, no 30s poll while open. Operators who want real-time freshness click the [Resolve & test bindings] button (§5.1). The subscription model (push from `manager.broadcast()` whenever a bound container/source changes state) is post-v1 work — adds an event-fan-out concern that does not pull its weight before users see the drawer in anger. Documented here so the v2 designer doesn't have to re-derive the tradeoff.
- **Spawn-time:** Phase 1 of resolution (§4.1) re-asserts every binding. If the underlying resource is gone, the runner records `agent_runs.status='failed'` with `error="binding_stale: containers.n8n_prod (container 9a02b9... not found)"` and never spawns the subprocess.
- **Mid-run (rare):** if a container disappears mid-run, the next call against `ContainerHandle.<verb>()` raises `BindingStale`; the agent's harness catches and records as a failed step.

The constraint that decided it: a quiet pre-flight warning is information; a spawn-time hard error prevents wasted token spend. They serve different audiences (the operator editing vs the runtime invariant).

### Q3. Binding scopes vs MCP scopes (E1) — same mechanism or separate?

**Recommendation: separate.**

- **E1** is *visibility*: "which tenants/agents are allowed to SEE this MCP server at all." Lives on the MCP server registration (`config["mcp_servers"][i].scopes`), filtered at MCP discovery time.
- **D1** is *attachment*: "which MCPs THIS specific agent uses, and which tools within them." Lives on the agent's `bindings.mcps[]`.

A binding is only valid if E1 visibility allows it (the runner asserts this at Phase 1 — if the agent's tenant is excluded by E1, the resolver raises). But the two are different concerns:

- E1 keeps an MCP server out of the picker entirely for tenants that shouldn't know it exists.
- D1 lets a tenant who CAN see the MCP server choose, per-agent, whether to use it and which tools.

Conflating them would make the picker show "you have this MCP available" and then have the resolver silently strip it at spawn. Worse UX, more confusion.

### Q4. What about Claude Code subagents?

**Recommendation: D1 v1 is Pydantic-only. Claude subagent bindings as a follow-up.**

Claude Code subagents live at `.claude/agents/<name>.md` with frontmatter, not YAML, and their tool-binding mechanism is the `tools:` frontmatter list (e.g. `tools: Read, Bash, Grep`) which names *Claude tools*, not external resources. Adapting D1 to Claude subagents means:

1. Decide whether bindings live in the markdown frontmatter (probably not — it's not the right primitive) or a sidecar file (`<name>.bindings.yaml` next to the `.md`).
2. Decide how Claude Code's tool model integrates with our `databases` / `containers` etc. (it doesn't — Claude Code agents would consume bindings via MCP tools the harness mounts).
3. Decide whether the runtime injection happens at all — Claude Code subagents are spawned by the parent Claude session, not by AgeniusDesk's runner. The dashboard cannot inject grants into a process it does not spawn.

Three open design questions = a separate spike. D1 v1 covers Pydantic agents only. The schema (§3.3) is general enough that a future Claude-subagent extension can reuse it; we add a `runtime: claude-code` switch on the agent definition (already present, §3.1) and a separate resolver path under `bindings/resolver_claude.py`.

The plan notes (§D6, §M1) reference Claude Code as part of the unified registry. That is read-only enumeration — D1 is about authoring + binding, which Claude Code subagents handle through their own mechanisms today. We continue to surface Claude subagents in the registry without binding them under D1.

### Q5. Backwards compat for existing in-the-wild Pydantic agents

**Recommendation: bindings are advisory until the user opts in.**

Existing `data/agents/*.py` files keep working unchanged. The runner reads `<slug>.bindings.yaml` if present; if absent or empty, no `Deps` is injected and no grant is minted (the subprocess gets the legacy env). The existing `vault` template (`builder.py:51-80`) continues to function via raw env vars. We add a deprecation banner on the legacy template ("This template uses raw env vars. Convert to bindings for F3 hardening — [Convert →]") that the K4 wizard can also flag.

Once 100% of in-house agents are converted (sometime post-GA), we remove the legacy env injection. Tracked separately.

## 11. Storage & migration

### 11.1 Today's storage
- `data/agents/<slug>.py` — Python source.
- `data/agents/<slug>.py` first-line comments (`# name: …`, `# description: …`, `# prompt: …`) parsed via `read_agent_metadata()` (`builder.py:128-143`).

### 11.2 Post-D1 storage (additive, no rewrite)
- `data/agents/<slug>.py` — unchanged.
- `data/agents/<slug>.bindings.yaml` — new, optional. Validated against `AgentBindings` (§3.3). Empty `{}` if the agent has no bindings.
- `data/agents/<slug>.meta.yaml` — new, optional. Holds the canonical `name`, `description`, `runtime`, `model`. Today these come from comment-frontmatter; new agents created via Agent Lab post-D1 write the meta file. Old agents fall back to the comment parser.

The three files together compose the canonical agent definition. The Pydantic model is `AgentDefinition = {meta: ..., code: str, bindings: AgentBindings}`.

**Sidecar invariant (load-bearing):** `<slug>.bindings.yaml` and `<slug>.meta.yaml` are not free-standing files — they are a sidecar pair that travels WITH the `<slug>.py`. Every tool that operates on agents treats the trio as one unit:

- **Import / export:** the agent-export tarball includes all three files for a given slug. Importing one without the others is rejected by the importer with "incomplete agent bundle: missing bindings/meta sidecar."
- **`.gitignore`:** if a project gitignores `data/agents/*.py`, it must also gitignore the sidecars (and vice versa). The CONTRIBUTING note for `data/agents/` calls this out.
- **Registry discovery:** `list_agents()` discovers by `*.py` and then attaches sidecars; an orphan `*.bindings.yaml` (no matching `.py`) is logged at WARNING and skipped, never surfaced. An agent `.py` with no sidecars is treated as legacy (per Q5) and the empty sidecar is written on first read.
- **Rename / delete:** renaming `triage.py` → `triage_v2.py` MUST rename the sidecars in lockstep. Builder's `PUT /api/agents/{slug}` rename path is responsible for this; manual filesystem edits that break the trio are an operator footgun documented in `docs/contributing.md`.
- **Backups:** `data/agents/` is backed up as a directory, not file-by-file; the trio stays consistent because there is no cherry-pick path.

The invariant means the agent definition is conceptually one record sharded across three files for human-editability reasons (the `.py` opens cleanly in any editor without YAML noise). Tooling MUST hide the sharding.

### 11.3 Migration on first read

`backend/modules/agents/storage.py` (or a new `agents/definition.py`) gains:

```python
async def load_definition(slug: str) -> AgentDefinition:
    code = read_agent_file(slug)             # existing
    meta = _load_meta(slug) or _meta_from_comments(code)   # fallback to old parser
    bindings_path = AGENTS_DIR / f"{slug}.bindings.yaml"
    if not bindings_path.exists():
        bindings_path.write_text("{}\n", encoding="utf-8")  # write-back-on-read
    bindings = AgentBindings.model_validate(yaml.safe_load(bindings_path.read_text()) or {})
    return AgentDefinition(meta=meta, code=code, bindings=bindings)
```

Default for existing rows: `bindings = {}` (every category empty). On the next save (`PUT /api/agents/{slug}`), the file is rewritten with whatever the user chose. No destructive data change at first read — the empty-bindings file is informational.

### 11.4 Rollback

- Delete every `*.bindings.yaml` and `*.meta.yaml` file. Existing agents continue to work because the comment-parser fallback covers metadata, and the runner treats absent bindings as legacy mode.
- The new endpoints (`/api/agents/{slug}/...`) return 404 if their handlers are removed, but the legacy `/api/agents/builder/files/{name}` endpoints continue to function.
- The Vault `grants` and `grant_audit` tables are purely additive; `DROP TABLE grants; DROP TABLE grant_audit;` reverts.
- Single feature flag `AGD_AGENT_BINDINGS_ENABLED` (default `true` once shipped) gates the resolver. When `false`, the runner ignores `*.bindings.yaml` files entirely.

## 12. Tenancy hook (C1, deferred)

`AgentBindings` already has the right shape for tenancy because the resources it references are tenant-scoped:

- `knowledge[].source_id` → C1 will scope `knowledge_sources` rows by `tenant_id`. The resolver's knowledge fan-out (§4.3.4) already takes the union of bindings + tenant shared sources, which is the C1 model.
- `secrets[].ref` → F-spec `secret_refs.tenant_id` is already in the schema. The resolver's grant-mint (§4.2) passes the agent's tenant through; Vault scopes the resolution.
- `containers[].container_id` → C1 will need to decide whether containers are tenant-owned (likely yes, via a new `containers.tenant_id` column). The resolver will assert ownership at Phase 1.
- `databases[].container_id` → same as containers.
- `mcps[].slug` → E1 already speaks in tenant scopes. The resolver inherits.

**Hook locations** (where the `tenant_id` parameter threads through, today defaulting to `'default'`):

| Function | Today | C1 |
|---|---|---|
| `resolve_bindings(agent_slug, *, tenant_id='default', flow_id=None, node_id=None)` | `tenant_id` accepted but not used | Filters every category lookup by `tenant_id`. |
| `mint_grant(..., tenant_id='default')` | passed to Vault as a body field | Vault uses it to scope `secret_refs` lookup. |
| `KnowledgeClient.search(query, *, tenant_id='default')` | filters bindings only | Adds tenant shared sources. |
| `GET /api/agents/{slug}/resolve` | implicit `tenant=default` | Reads tenant from session. |

We do **not** add a `tenant_id` field to the agent definition itself (an agent belongs to a tenant via its file location, eventually `data/tenants/<tid>/agents/<slug>.*`). C1 decides the directory layout.

### 12.1 C1 starter inventory — every place `tenant_id='default'` lives or will live

Future C1 work greps this list rather than going on a discovery hunt. Verified via `grep -rn "tenant_id\|tenant=\|tenant:" --include="*.py"` on 2026-04-25.

**Already in code today** (default `'default'`, no filtering yet):

| File | Line | Surface |
|---|---|---|
| `vault/migrations/001_secret_refs.py` | 12 | `secret_refs.tenant_id TEXT NOT NULL DEFAULT 'default'` column. Index `idx_secret_refs_tenant` exists; no `WHERE` filter consumes it yet. |
| `backend/modules/assistant/baseline/loader.py` | 40, 65, 97, 158 | `_path_for(tenant_id)`, `read(tenant_id='default')`, write+render functions accept the param; v1 always returns `data/baseline/baseline.md` regardless. |
| `backend/modules/assistant/providers.py` | 267 | Reads `primary_cfg.get("tenant_id", "default")` from the resolved n8n instance config and threads it into `_constitution.render(...)`. The only end-to-end flow today. |
| `backend/modules/assistant/bindings/resolver.py` | 30, 62, 76, 87, 98, 110 | `resolve_bindings(..., tenant_id='default')` plus per-category `_resolve_*(*, tenant_id=...)` helpers. Stubs only; param is accepted, never consumed. |

**Will be added by F2 / D1 implementation** (this spec + F-spec):

| File | Surface | When it lands |
|---|---|---|
| `vault/main.py` | `_resolve_secret_ref_via_table(name, tenant_id='default')` — F-spec §7. Vault sidecar resolver, where `WHERE tenant_id = ?` joins the secret_refs lookup. | F2 builder pass. |
| `backend/modules/vault/router.py` | `tenant_id` body field on `POST /api/vault/refs`, query param on `GET /api/vault/refs`, threaded from dashboard session. F-spec §6.1 / §7. | F2 builder pass. |
| `backend/modules/admin/router.py` | `tenant_id` body field on `POST /api/admin/secrets/copy-to-infisical` and `copy-from-infisical`. F-spec §7. | F2 builder pass. |
| `backend/modules/assistant/bindings/grant.py` | `mint_grant(..., tenant_id='default')` — body field forwarded to Vault `POST /v1/grants`. D1 §4.2. | D1 builder pass. |
| `backend/modules/agents/runtime/agd_runtime/knowledge.py` | `KnowledgeClient.search(query, *, tenant_id='default')` — fan-out hook. D1 §4.3.4. | D1 builder pass. |
| `backend/modules/agents/router.py` | `GET /api/agents/{slug}/resolve` reads `tenant_id` from session (today implicit `default`). D1 §6.2. | D1 builder pass. |

**Will be added by C1 itself** (does not exist anywhere yet):

| File | Surface | C1 work |
|---|---|---|
| `backend/database.py` `_migrate()` | `ALTER TABLE knowledge_sources ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default'` (table currently has no such column — confirmed via `backend/modules/knowledge/storage.py`). | Schema migration. |
| `backend/modules/knowledge/storage.py` | Every `SELECT * FROM knowledge_sources` (lines 28, 38, 45) gains `WHERE tenant_id = ?`. Insert (line 55) writes the column. | Filter add. |
| `backend/modules/knowledge/router.py` | `tenant_id` from session threaded into storage calls. | Param thread. |
| `backend/modules/dashboard_mcp/server.py` | Knowledge search tool gains tenant scoping (currently unfiltered). | Filter add. |
| `backend/modules/docker_mgr/` | If C1 decides containers are tenant-owned (likely): `containers.tenant_id` column or a separate `container_ownership` table. Resolver in D1 §4.1 will assert ownership. | Schema decision. |
| Session / auth layer (TBD) | Source of truth for "the active tenant for this request." Today the `tenant_id` plumbing reads from `primary_cfg` (n8n instance metadata); C1 picks the canonical source (per-user, per-instance, header, or session) and refactors `providers.py:267` accordingly. | Auth refactor. |

**Touched by docs only** (no code action — kept here so the inventory is exhaustive):
- `docs/specs/d1-agent-resource-bindings.md` (this file, §12)
- `docs/specs/f-secrets-architecture.md` §7
- `docs/specs/c3-baseline-instructions.md` (C3 spec — references the same `loader.py` hook)
- `docs/notes-2026-04-25.md` §C1
- `ROADMAP.md`, `README.md`, `CHANGELOG.md` — narrative only

C1's first PR should: (1) pick the auth/session source, (2) add the `knowledge_sources.tenant_id` migration, (3) replace every `tenant_id='default'` literal in the table above with a real read from session. The schema work in F2/D1 is forward-compatible with whatever C1 picks because the column already exists in `secret_refs` and the parameter already threads through the bindings resolver.

## 13. Verification (when builder lands D1)

For each item:

- **Schema validation:** `AgentBindings.model_validate(yaml)` round-trips the §3.1 example.
- **Resolver:** unit tests in `tests/test_bindings_resolver.py` cover: happy-path resolve, stale container, missing secret, MCP unreachable, knowledge source disabled.
- **Grant minting:** integration test that runs `mint_grant` against a stubbed Vault, then asserts the grant fetches succeed for in-list aliases and 401 for out-of-list aliases.
- **F3 boundary extension:** `tests/test_secrets_security_boundary.py` § new D1 block — agent definition with a canary secret, drive `/api/agents/.../resolve` and a real spawn, assert canary never appears in any of: agent definition file, resolve response, grants table, grant_audit table, agent_runs table, WebSocket events, log lines.
- **Backwards compat:** existing `*.py` agents without bindings continue to spawn and run unchanged.
- **Migration idempotency:** loading an existing agent twice writes `*.bindings.yaml` once (empty), does not re-write on second load.
- **Verb allow-list:** integration test that creates a container binding with `allow: [logs]`, attempts `restart` from the agent, asserts `BindingDenied` and a failed step record.
- **Read-only DSN:** integration test against a real PG container with an `agd_ro` role, asserts the assembled DSN cannot INSERT.
- **Merge contract:** unit tests for `merge_bindings` covering add, remove, alias-replace, duplicate-alias rejection.
- **Resolve endpoint never leaks:** assertion that no field in the `/resolve` response contains a substring matching any registered secret's resolved value.

## 14. Stubs shipping in this PR

- `backend/modules/assistant/bindings/__init__.py` — package marker.
- `backend/modules/assistant/bindings/schema.py` — Pydantic models per §3.3 (skeleton, fields only, no validation logic beyond the basics).
- `backend/modules/assistant/bindings/resolver.py` — function signatures + TODO comments mirroring §4.1 / §4.2 / §4.3.
- `backend/modules/assistant/bindings/merge.py` — function signature + docstring referencing §8.2.
- `frontend/js/views/agent-builder.js` — visual-only Bindings drawer markup, gated behind `// TODO D1 impl` comment, button toggles drawer visibility but lists are empty.

No backend wiring, no migration call, no API routes added. Spec is **draft**; implementation is the next pass.

## 15. Hand-off — agd-builder punch-list

Ten ordered steps. Each is one PR-shaped unit; do them in order so each step's tests can land green before the next one starts. References point back to spec sections that hold the contract.

1. **Land the schema models.** Fill `backend/modules/assistant/bindings/schema.py` per §3.3 — `DatabaseBinding`, `ContainerBinding`, `SecretBinding`, `MCPBinding`, `KnowledgeBinding`, `AgentBindings`. Honor §5.4: `DatabaseBinding.secret_ref: str | None`. Add unique-alias validators per category. Unit test round-trips the §3.1 example YAML.

2. **Land the merge function.** Fill `backend/modules/assistant/bindings/merge.py` per §8.2. Pure function `merge_bindings(canonical: AgentBindings, overrides: dict) -> AgentBindings`. Unit tests cover add, remove, alias-replace, duplicate-alias rejection per §13.

3. **Land storage + canonical loader.** Add `backend/modules/agents/definition.py` with `load_definition(slug)` / `save_definition(slug, defn)` per §11.3. Honor §11.2 sidecar invariant — read+write the trio (`<slug>.py`, `<slug>.bindings.yaml`, `<slug>.meta.yaml`) atomically. Write empty `{}` bindings file on first read of a legacy agent. Test: load existing `vault.py` template twice, assert sidecar file written once, contents stable.

4. **Land Vault `grants` migration + endpoints.** Create `vault/migrations/002_grants.py` per §4.2 with the `grants` and `grant_audit` tables. Wire `_migrate_grants` into `vault/main.py` `lifespan()`. Add `POST /v1/grants`, `GET /v1/grants/{token}/credential?alias=NAME`, `DELETE /v1/grants/{token}`. Auth: requires admin token (§6.2 of F-spec). Tests: mint a grant, fetch in-list alias (200), fetch out-of-list alias (403), expire the grant (401).

5. **Land the dashboard-side resolver + grant minter.** Fill `backend/modules/assistant/bindings/resolver.py` per §4.1, and `backend/modules/assistant/bindings/grant.py` per §4.2. Resolver does §4.1 Phase 1 only (no plaintext, returns `ResolvedBindings`). Grant minter calls Vault `POST /v1/grants` via `backend/modules/vault/client.py` (extend with `mint_grant()` helper). Tests: stale container → `BindingResolveError`; missing secret ref → `BindingResolveError`; happy path returns the right shape.

6. **Land the agent-side runtime shim.** Create `backend/modules/agents/runtime/agd_runtime/` per §9.3 — `secrets.py`, `databases.py`, `containers.py`, `knowledge.py`, `mcps.py`. Wrap secret returns in `SecretValue` (F-spec §5.1). `DatabaseHandle` does lazy DSN assembly per §4.3.1. `ContainerHandle` re-asserts `binding.allow` at every call per §4.3.2. Mount the shim's path in `_build_harness` (`builder.py`). Test from a real spawned subprocess that imports `from agd_runtime import agd` and fetches a secret.

7. **Wire the runner.** Modify `backend/modules/agents/builder.py:_get_env()` per §9.2: drop the full `os.environ` copy, emit only `AGD_VAULT_GRANT_TOKEN`, `AGD_VAULT_GRANT_URL`, `AGD_AGENT_RUN_ID`, `PATH`, `PYTHONUNBUFFERED`. Modify `backend/modules/agents/pydantic_runner.py` to accept a `bindings` arg on `AgentRunner.run()` and call into the resolver + grant-minter before spawn. Default `bindings=None` keeps legacy agents working (Q5). Test: spawn an agent with no bindings → unchanged behavior; spawn with bindings → grant minted, only the four env vars in `/proc/<pid>/environ`.

8. **Land the API routes.** Add to `backend/modules/agents/router.py`: `GET/PUT /api/agents/{slug}`, `GET/PUT /api/agents/{slug}/bindings`, `GET /api/agents/{slug}/resolve` per §6.1 / §6.2. Resolve endpoint masks all secret values per §6.2. Rename path (PUT with new slug) honors §11.2 sidecar lockstep rename. Tests: round-trip a definition, validate the resolve response shape, assert no plaintext leaks.

9. **Build out the bindings drawer UI.** Replace the visual-only stub in `frontend/js/views/agent-builder.js` with a working drawer per §5. Five category cards with `[+ Add]` modals. Picker filters per §5.2. Q1 auto-attach + §5.4 sniff-miss fallback both wired. Stale-binding chip refresh **on agent-builder load + on save only** (§10 Q2 — no WebSocket subscription, no 30s poll). `[Resolve & test bindings]` button calls `/api/agents/{slug}/resolve`. Visual smoke test: drawer opens, all five categories pickable, save round-trips through `PUT /api/agents/{slug}`.

10. **Extend the F3 security-boundary test + ship feature flag.** Extend `tests/test_secrets_security_boundary.py` per §7.1 with the D1 surface block: agent definition with a canary secret, drive `/api/agents/.../resolve` and a real spawn, assert canary never appears in: agent definition file on disk, resolve response, `grants` table, `grant_audit` table, `agent_runs` table, WebSocket broadcasts, log lines (caplog). Add `AGD_AGENT_BINDINGS_ENABLED` env var (default `true` once shipped); when `false`, `pydantic_runner.py` ignores `*.bindings.yaml` entirely (rollback per §11.4). Document the flag in `.env.example`.

**Out of scope for this hand-off** (parallel sessions can pick these up after step 10):
- M4 "Compiled" drawer UI consuming `/api/agents/{slug}/resolve?flow_id=X&node_id=Y` — D1 ships the endpoint and the merge function only.
- Claude Code subagent bindings (Q4) — separate spike.
- `read_write` knowledge mode (§3.2.5) — gated behind `AGD_KNOWLEDGE_RW_ENABLED`, untouched by D1 v1.
- WebSocket-driven stale-binding refresh (§10 Q2) — post-v1.
