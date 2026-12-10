# Spec: workspaces (scoped views today, tenancy later)

Status: IN PROGRESS. Phase 0 landed 2026-09-07 (`backend/config.py` workspace records, `backend/workspaces.py` resolution, the audit scope field, migration 007). Phase 1 landed 2026-09-07 (read scoping across instances, errors, promotion runs, agent runs and `/api/status`, plus `GET /api/workspaces`); Docker and Kubernetes inventory moved to phase 3, see the phase table. Phase 2 landed 2026-09-07 (sidebar switcher, Settings > Workspaces, workspace CRUD and the instance move route, live-event filtering). Phase 3 open. Section 9 (hard tenancy) landed 2026-10-28 as login spec phase 6: the record moved to Postgres under its org, `all` is the session's org, per-org ingest tokens; see `docs/specs/2026-10-24-login-and-auth.md` section 11f for what stays shared.
Date: 2026-09-07
Owner: The maintainer
Scope: `M:\Code\agdenterprise-v2`.
Decision 2026-09-07 (The maintainer): **scoped workspaces first.** One control plane, one operator identity, a workspace as a scope over instances and everything that hangs off them. Full row-level multi-tenancy stays on the table as a later tightening of the same model, not as a competing design.

Related: `docs/specs/2026-09-07-n8n-topology-and-kubernetes.md` (runtimes and targets a workspace's instances live on), `docs/specs/cost-tracking.md` (rollups this makes per-workspace), `docs/specs/f-secrets-architecture.md` (the secret store this scopes over).

## 1. Goal

The product pitch is "Datto RMM for n8n": an agency, MSP, or freelancer managing n8n for several clients. Today every view is fleet-wide and the only division is a single globally active instance. That is a single-client tool. The gap to close first is *separation of view*, not *separation of trust*: an operator running six clients needs "show me Acme" in one click, with errors, promotions, deploys, agents, and reporting following that choice.

1. **A workspace is a named scope over instances.** Every managed instance belongs to exactly one workspace; `default` exists from the first boot and holds everything that exists today.
2. **Scope is resolved per request, never stored as server state.** The switcher is a header, not a mutation. The existing globally-active instance is the mistake this must not repeat.
3. **Everything downstream follows the instance.** Errors, health, promotions, deploys, agent runs, and the dashboard tiles filter through the workspace's instance ids, without a new column on every table.
4. **The honesty rule.** A workspace is a view scope, not a security boundary. Any operator can switch to any workspace. The UI says so, the docs say so, and nothing in this spec claims isolation it does not enforce. Section 4.9 lists exactly what is not enforced and section 9 lists what it would take.

Non-goals: per-workspace accounts or login, per-workspace encryption keys, cross-workspace RBAC, billing, white-labelling. Those belong to hard tenancy (section 9).

## 2. Vocabulary

- **Workspace.** A named scope with an id, a display name, and a colour. Holds instances. `default` always exists and cannot be deleted.
- **Active workspace.** The caller's current scope for one request, from the `X-AGD-Workspace` header or `?workspace=`. The literal `all` means unscoped, which is today's behaviour.
- **Scoped resource.** A resource whose workspace is derived from its instance (errors, promotions, health rows, deploys, agent runs).
- **Shared resource.** A resource with no instance and no workspace column: the notes vault, modules, providers and jobs, themes, the secret store itself. Shared until a later phase says otherwise.
- **Tenant.** Reserved for hard tenancy. Not used by this spec, which is why the concept is named *workspace*.

## 3. Current state (measured 2026-09-07)

| Area | Today | What workspaces need |
|---|---|---|
| Instance record (`backend/config.py`) | list in the Fernet-encrypted `data/config.json`, one entry marked `active`, switched by `POST /api/n8n/instances/{id}/activate` (server-side, global, shared by every browser) | a `workspace_id` per instance; the active-instance mutation is untouched but stops being the only division |
| `tenants` and `instances` tables (`001_foundation.sql`) | created on every install, `tenant_id` defaults to `'default'`, **no runtime code reads or writes them** (only `migrations/data_migrate_legacy.py`, which nothing calls) | dead scaffolding from the retired v0.1 line. Do not build on it; decide its fate in section 8 |
| `tenant_id="default"` in code | threaded as a literal through `assistant/baseline/loader.py`, `assistant/bindings/*`, `agents/builder.py`, `agents/router.py` | rename to `workspace_id` when those call sites are touched, or leave and map. Section 8 |
| `errors` | `instance_id TEXT NOT NULL DEFAULT ''`, indexed `(instance_id, occurred_at DESC)` | scope by instance id set. Rows with an empty `instance_id` (pre-2026-04-24 webhooks) are unscoped and show everywhere |
| `health_checks` | `endpoint_name`, `endpoint_url`, no instance id | join by URL or leave fleet-wide. Per-role health (`GET /api/n8n/instances/{id}/health`) is already per-instance and needs nothing |
| `promotion_runs` | `source_instance_id`, `target_instance_id` | a run belongs to a workspace when either end is in it; a cross-workspace promotion is the interesting case (section 4.5) |
| `langgraph_runs` | `agent_id`, `target`, no instance column | add `workspace_id`, written from the request scope at run start. The only new column this spec asks for |
| `messages`, `metric_snapshots`, `notification_routes` | no instance | shared |
| `module_installs`, `data/modules/` | install is host-wide | shared. Per-workspace module enablement is out of scope |
| Secrets (`secrets.json`, `secret_scope.json`) | `secret_scope.json` maps a secret to instance ids, consulted **only** by the n8n credential mirror; `_resolve_secret_ref` ignores it | reuse it for presentation (a secret scoped entirely inside one workspace shows there), never claim enforcement |
| Docker hosts, clusters (`data/docker_hosts.json`, `data/clusters.json`) | flat registries | optional `workspace_id`, null = shared, so a client's own cluster can be hidden from other scopes |
| Notes vault (`data/workspace/`) | one Obsidian-compatible tree, `user/ agent/ docs/ workflows/ research/ shared/ sessions/` | shared in phase 0 through 3. Naming collision to resolve: the vault directory is already called `workspace`. Section 8 |
| Frontend | instance selector in `app.js` built from `GET /api/n8n/instances`, active flag server-side | a workspace switcher above it, choice in `localStorage`, sent on every request |
| Roles (`backend/roles.py`) | admin bearer or edge identity, else operator; no accounts | unchanged. Workspaces do not add a role dimension in this spec |

Two facts shape the design. First, the instance list lives in a file that every consumer reads synchronously, so a workspace field there costs nothing at any call site. Second, almost every scoped table already carries an instance id, so scoping is a filter over an id set rather than six migrations and six backfills.

## 4. Design

### 4.1 The workspace record

Workspaces live in `data/config.json` next to the instances, for the same reason instances do: small, operator-managed, no history, read on every request.

```json
{
  "workspaces": [
    {"id": "default", "name": "Default", "color": "#ff6d5a", "created_at": "2026-09-07T12:00:00Z"},
    {"id": "ws_acme", "name": "Acme", "color": "#4c8bf5", "created_at": "..."}
  ],
  "instances": [
    {"id": "n8n-1", "name": "...", "workspace_id": "default", "...": "..."}
  ]
}
```

`backend/config.py` gains `get_workspaces()`, `get_workspace(id)`, `save_workspace(...)`, `delete_workspace(id)` (refuses `default`, refuses a workspace that still holds instances), and `instance_ids_in(workspace_id)`. A missing or unknown `workspace_id` on an instance reads as `default`, so an older `config.json` needs no migration and a downgrade loses nothing but the grouping.

### 4.2 Resolving the active workspace

A FastAPI dependency in a new `backend/workspaces.py`:

```python
async def current_workspace(request: Request) -> str:
    """The caller's scope for this request: a workspace id, or "all"."""
```

Order: `?workspace=` query parameter, then the `X-AGD-Workspace` header, then `all`. An unknown id is a 400, not a silent fallback to `all`, so a stale browser tab cannot quietly widen its own view. The value goes into the audit context alongside the actor (`backend/audit.py`), so every mutation records the scope it was made under.

`scope_filter(workspace)` returns `None` for `all` or the list of instance ids otherwise, and routers use it as `WHERE instance_id = ANY($1)`. One helper, one place to fix.

Deliberately *not* server state: no active-workspace mutation, no cookie set by the backend. The existing `POST /api/n8n/instances/{id}/activate` stays as it is (it is load-bearing for the assistant and the n8n proxy default), but activating an instance outside the active workspace is refused with a 409 so the two selections cannot drift.

### 4.3 Scoping reads

| Route | Change |
|---|---|
| `GET /api/n8n/instances` | filter by workspace unless `all`; each record carries `workspace_id` |
| `GET /api/errors`, `/grouped`, `GET /api/errors/{id}` | `instance_id = ANY(scope)`; unscoped legacy rows (empty `instance_id`) included in `all` only |
| `GET /api/status`, dashboard tiles, `public_api.summary` | counts computed over the scope |
| `GET /api/promote/runs`, `/runs/{id}` | a run is in scope when either endpoint is |
| `GET /api/containers`, `/api/k8s/releases` | **Moved to phase 3.** These list what is on a host or in a cluster, not what belongs to an instance, so filtering only the bundle-linked rows produces a half-scoped inventory. They scope once the host and cluster registries carry `workspace_id` |
| `GET /api/langgraph/runs` | `workspace_id` column, written at run start. A run started fleet-wide stays visible under `all` only: a run belongs to the scope it was started under |
| Everything else | unscoped, and says so in the response nowhere: shared resources simply do not take the parameter |

WebSocket broadcasts stay fleet-wide on the wire; the client drops events whose `instance_id` is outside its scope. Broadcasting per scope would need per-connection subscriptions, which is a phase 4 concern at best and pointless while every operator can see everything anyway.

**Resolved during phase 1.** Three rules the routes now encode, each of which had a wrong-looking alternative:

- An **empty workspace shows nothing**, not everything. `scope_filter` returns `[]` there and `None` only for `all`, and the errors collector turns an empty id set into a `FALSE` clause rather than dropping the filter.
- The **global active instance does not leak across scopes.** `GET /api/errors` defaults to the active instance; when that instance belongs to another workspace the route falls back to the caller's own instances instead.
- An **explicitly requested out-of-scope instance is a 404**, not a silent empty list, so a hand-made request says what happened.

The public API (`/api/public/*`, key-authenticated, consumed by Home Assistant) is deliberately unscoped: scoping it means the API key carries a workspace, which is a tenancy question rather than a view question.

### 4.4 Scoping writes

Creating an instance stamps the active workspace (`all` means `default`). A deploy from Containers or Targets stamps the workspace it was started under onto the resulting instance record. Moving an instance is one explicit route, `PUT /api/n8n/instances/{id}/workspace`, operator role, audited: nothing else reassigns silently, because a silent reassignment is how a client's errors end up in another client's view.

### 4.5 Cross-workspace promotion

Promotion is the one flow where crossing scopes is legitimate: a shared build instance promoting into several client instances. The rule: `POST /api/promote/run` accepts a target in another workspace only when the request carries `allow_cross_workspace: true`, and the run row records both workspaces. The preflight response names the crossing so the operator sees it before confirming, and the audit line carries both ids. Rollback follows the run, not the current scope.

### 4.6 Secrets

No new mechanism. `secret_scope.json` already maps a secret to instance ids; a secret whose scope is non-empty and entirely inside one workspace is presented under that workspace in Settings > Secrets, everything else is presented as shared. The Secrets view gains a filter, not an enforcement point, and the existing warning in `config.is_secret_allowed_on_instance` gets a matching line in the UI: **any module that resolves `$NAME` gets the value regardless of scope.** Section 9 is where that changes.

### 4.7 Agents and the Harness

`langgraph_runs` gains `workspace_id` (migration 007, default `''` meaning unscoped, backfilled to `default`). The runner writes the request scope; the fleet view filters by it. Agent *definitions* stay global: the catalog is code-defined plus the workspace-agent directory, and per-workspace agent catalogs are a phase 4 question, not a phase 1 one.

The notes vault stays a single tree in phases 0 through 3. Per-workspace subtrees (`clients/<workspace>/...`) are attractive and cheap to add later, but the vault is also the agents' scratch space and the seeded skills live there, so splitting it early buys confusion. Phase 4 revisits it together with the directory-name collision in section 8.

### 4.8 UI

- A workspace switcher above the instance selector in the sidebar: name, colour dot, "All workspaces" as the first entry. Choice in `localStorage`, sent as `X-AGD-Workspace` by `api()` in `frontend/js/api.js`, the single wrapper every view goes through. One place to add the header. Since 2026-11-24 (issue #40) the choice is also on every view URL as `?ws=<id>` (`ws=all` for all workspaces); a `ws` the user can see wins over `localStorage`, any other value is ignored. See `docs/architecture.md`, "Workspace and active instance in the browser".
- Switching workspaces re-renders the current view and reloads the instance list.
- A scope stored in the browser that no longer exists (deleted in another tab or on another machine) must not brick the dashboard: the client falls back to fleet-wide once and retries, rather than turning every request into a 400. Covered by `tests/js/workspace_scope_check.mjs`.
- Settings > Workspaces: create, rename, recolour, archive (refused while it holds instances), and a plain sentence under the list: *A workspace scopes what you see. It is not a security boundary; every operator can switch between workspaces.*
- Instance rows in Settings > Instances show their workspace and offer Move.

### 4.9 What this does not enforce, stated plainly

- Any operator can switch to any workspace. There is no per-workspace authorisation, because there are no accounts.
- Secret resolution ignores workspaces entirely. A module or agent in one workspace can resolve a secret presented under another.
- Modules are installed host-wide and their routes are not scoped.
- The Harness vault is shared, so a workspace-scoped agent can read another workspace's notes.
- The audit log records the scope of an action; it does not restrict one.

That list is the definition of "scoped workspaces". A customer who needs any line of it to be false needs section 9, and should be told so rather than sold this.

## 5. Phases

| Phase | Content | Done when |
|---|---|---|
| 0 | `workspaces` in `config.json`, `workspace_id` on instances, `backend/workspaces.py` with `current_workspace` and `scope_filter`, audit field, migration 007 for `langgraph_runs.workspace_id` | **Landed 2026-09-07.** Every install has `default`, nothing else behaves differently, suite green (1179 passed, 2 skipped) |
| 1 | Read scoping across instances, errors, status, promotion runs, agent runs; `GET /api/workspaces` for the switcher | **Landed 2026-09-07.** `X-AGD-Workspace: ws_x` narrows every list route; `all` reproduces the previous output. Containers and clusters deferred to phase 3 (see 4.3) |
| 2 | Frontend switcher, Settings > Workspaces, the boundary sentence, Move on instance rows, and the routes they need (`POST/PUT/DELETE /api/workspaces`, `PUT /api/n8n/instances/{id}/workspace`) | **Landed 2026-09-07.** An operator can create Acme, move instances into it, and work inside it. The move route came forward from phase 3, because phase 2's own acceptance criterion needs it |
| 3 | Write stamping (new instances and deploys inherit the active scope), `workspace_id` on Docker hosts and clusters and the container and release inventory scoped through them, cross-workspace promotion consent | a deploy started in Acme produces an Acme instance; a promotion out of Acme requires the flag |
| 4 | Per-workspace rollups (ties into the cost spec), agent catalog scoping, vault subtrees, WebSocket per-scope filtering | decided at the time, on evidence from phases 0 through 3 |

Phases 0 through 3 are the deliverable this spec commits to. Phase 4 is a list of known follow-ups, not a promise.

## 6. Migration and compatibility

- No data migration for instances: absent `workspace_id` reads as `default`.
- One schema migration (007) with its rollback, adding a defaulted column to `langgraph_runs`.
- A client that sends no header keeps today's fleet-wide behaviour, so the API stays backwards compatible for the MCP server, the agents' HTTP toolset, and any operator script.
- The dead `tenants` and `instances` tables are left alone by this spec. See section 8.

## 7. Tests

- `tests/test_workspaces.py`: record CRUD, `default` undeletable, non-empty workspace undeletable, unknown id on an instance reads as `default`.
- Resolution: query beats header, unknown id is a 400, missing scope is `all`, the audit context carries the scope.
- Scoping: seed two workspaces with instances and errors, assert every scoped route returns only in-scope rows, and assert `all` matches the pre-change output.
- Cross-workspace promotion: refused without the flag, recorded with both ids when allowed, rollback works from either scope.
- Activation conflict: activating an out-of-scope instance is a 409.
- Frontend: `node --check` plus a header-presence assertion in the api wrapper test if one exists by then.

## 8. Open decisions

1. **The dead `tenants` / `instances` tables.** Drop them in a migration, keep them as the landing zone for hard tenancy, or repurpose `tenants` as the workspace table and move workspaces out of `config.json`. Recommendation: keep, do not build on them, revisit at section 9. Dropping user-visible tables for tidiness is not worth a rollback path.
2. **The name collision.** `data/workspace/` is the notes vault; this spec's noun is *workspace*. Options: rename the concept (Spaces, Clients, Groups), rename the vault directory (a data-path migration, and CE calls it the workspace too), or live with it and never abbreviate in code (`workspace_id` vs `vault_root`). Recommendation: live with it in code, and call it **Client** in the UI if the MSP framing wins, which also matches how the buyer thinks.
3. **`tenant_id="default"` literals** in the assistant and agents call sites: rename to `workspace_id` in phase 0, or leave until those paths are touched. Leaving them means two names for one absent concept.
4. **Whether the workspace should scope the assistant's default instance** (the assistant currently follows the globally active instance).

## 9. Later: what hard tenancy would take

For the record, so the phase 1 model is not mistaken for the end state. Hard tenancy means: accounts with a tenant id (the `users` table exists but is unused; `users.json` is the live store), a `tenant_id` on every scoped row with the filter applied in the data layer rather than in routers, per-tenant secret resolution (a real change to `_resolve_secret_ref`, which today is a global lookup), per-tenant module installs and module route policy, a per-tenant vault root, and tenant-aware audit and rate limiting. It also means an answer for the encryption key: one `data/.secret_key` for all tenants is acceptable for a single operator and not for a hosted service.

**Landed 2026-10-28** as login spec phase 6 (`docs/specs/2026-10-24-login-and-auth.md`, sections 6.3, 7 and 11f): accounts and orgs from that spec, the workspace record in Postgres under its org, `all` as the org's instances with the filter in the one scope helper, per-org ingest tokens with `org_id` on the ingest tables, org-held WebSocket events, the org on audit lines. Still open from the list below: per-tenant secret resolution, module installs, the vault root, and the encryption key.

The design above is deliberately shaped so that step is a tightening: the scope already exists as a request-scoped value, every scoped route already goes through one filter helper, and the workspace id is already on the instance record and in the audit context. What changes is who is allowed to choose the scope, and where the filter is enforced.
