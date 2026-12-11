Last updated: 2026-11-24

# Architecture

n8n Agency is a single FastAPI process (`backend/main.py`) that serves an HTTP API, a WebSocket, and a static vanilla-JS SPA. Modules are auto-discovered from `backend/modules/`. Storage is PostgreSQL plus a small set of files under `data/`. Since 2026-11-24 the instance list, the secret store and the other configuration stores are tables too (`backend/state_store.py`).

```
+----------------------------------------------------------------+
|  Frontend: vanilla JS ES modules, no build (frontend/)          |
|    index.html (SPA)   login.html (sign-in, setup, invites)      |
+----------------------------------------------------------------+
|  FastAPI app (backend/main.py)                                  |
|    middleware: session + CSRF, feature gate, module identity    |
|    auth routers (backend/auth/)   module routers   /ws          |
|    /api/v1 sub-app (public API)   /api/mcp-dashboard (MCP)      |
+----------------------------------------------------------------+
|  Background: LeaderLoop jobs, LLM Cost hub, interval scheduler  |
+----------------------------------------------------------------+
|  backend/db.py  asyncpg pool, migrations 000 to 031             |
|  backend/state_store.py  instances, secrets, settings as rows   |
|  (secret values Fernet), read through a process cache           |
+----------------------------------------------------------------+
|  n8n instances (Community or licensed)   Docker hosts           |
|  Kubernetes clusters (official n8n Helm chart)   LLM providers  |
+----------------------------------------------------------------+
```

## Request lifecycle

1. **Static load.** `GET /` and every app path (`/fleet`, `/settings/account`, `/workflows/<id>`) serve `frontend/index.html`: the static mount in `backend/main.py` (`_SpaStaticFiles`) answers a path that is no file with the app page. It does not do that under `api`, `ws`, `js`, `css`, `fonts`, `brand`, `themes`, `modules`, `login`, `invite`, `docs`, `redoc` or `openapi.json`, nor when the last segment contains a dot; those stay 404. In `local` and `cloud` auth mode a request without a session is redirected to `/login?next=<path>` (`frontend/login.html`, `frontend/js/login.js`). `/invite/{token}` and `/login/sso/{org}` redirect into the login and SSO flows.
2. **Init.** `app.js:init()` calls `GET /api/status`, applies the `features` map and the `auth` block from the response, then runs `loadWorkspaces()`, `loadInstances()` and `loadThemeDropdown()` in parallel. If `status.configured` is false, or `?wizard` is in the URL, it opens the first-run wizard (`frontend/js/wizard.js`). When `/api/status` answers 403 (second factor not enrolled yet), init reads `GET /api/auth/state` instead and shows the Settings tab `api.js` redirected to.
3. **Routing.** `frontend/js/router.js` maps a URL to a view and its options and back (pure functions, checked by `tests/js/router_check.mjs`). `app.js` renders the view the address bar names, pushes a history entry per navigation, replaces it for redirects and tab switches, and re-renders on `popstate`. Old `#view` links, with or without a query, are rewritten to their path.
4. **Per-view fetch.** Each view in `frontend/js/views/` exports an async `render(container)` and fetches its own data on navigation. `frontend/js/api.js` sends the selected workspace on every request.
5. **WebSocket.** `connectWS()` opens `/ws`, the single route registered with `@app.websocket("/ws")`. In `local` and `cloud` mode the upgrade must carry a valid session cookie, otherwise the socket closes with code 4401. `backend/websocket.py` holds the session's org on the connection and decides per event who receives it. The session it decides with is read from Postgres at most once per socket every 5 seconds (`SESSION_CACHE_SECONDS`), not on every event. So a revoked or expired session, a removed membership, or a changed role or workspace grant stops delivery within 5 seconds. The loop in `/ws` reads the session fresh every 30 seconds and closes the socket with 4401 when it is gone, also when no event flows. Events broadcast: `error`, `message`, `n8n_event`, `langgraph:run`, `agent.started`, `agent.completed`, `otel:trace`, `otel:silent`, `backfill_progress`, `backfill_done`, `llm_cost:update`, `llm_cost:alerts`, `llm_cost:lifecycle`, `queues:sample`.

   Delivery rule for a signed-in socket (`local` and `cloud` mode), in this order:

   | Event | Owner | Who receives it |
   |---|---|---|
   | Payload carries `org_id` (`error`, `message`, `n8n_event`) | that org | sessions of that org. With an `instance_id` too, the session needs a role on the instance's workspace. Without one, the session needs org-wide visibility (owner, admin, or a `*` grant) |
   | Payload carries `instance_id` and no `org_id` (`queues:sample`, `otel:trace`, `otel:silent`, `backfill_progress`, `backfill_done`) | the org of that instance, through its workspace | sessions of that org with a role on the instance's workspace |
   | Neither, or an `instance_id` that is not a stored instance (`llm_cost:update`, `llm_cost:alerts`, `llm_cost:lifecycle`, an `otel:trace` for an exporter not mapped to an instance yet, any module event) | the installation | installation administrators only: an owner or admin of the install's own org (`default`), or a socket opened with the admin bearer |
   | `langgraph:run`, `agent.started`, `agent.completed` | the installation | installation administrators only, whatever the payload carries |

   An installation event never goes to every org: in an install with several orgs that would show one tenant another tenant's activity. A member who is not an installation administrator gets no live push for LLM Cost: the page shows what it read when it opened, until it is opened again. In `edge` mode there is one org and no session, so a socket receives every event except the three agent run events, which need the admin bearer or an `AGD_EDGE_ADMINS` identity. A new event must put `instance_id` or `org_id` in its payload to reach anyone but installation administrators; `tests/test_websocket.py` fails on an event name it does not know.

JS is served by `serve_js()` in `backend/main.py`, which appends `?v=<BUILD_ID>` to every relative import. `BUILD_ID` is the process start time, so a restart invalidates the browser's module graph.

### Frontend views

`frontend/js/app.js` maps view ids to modules in `frontend/js/views/`. Community module views merge in at boot under `community:{module_id}` keys.

| View id | File | Notes |
|---|---|---|
| `dashboard` | `dashboard.js` | Overview |
| `workflows`, `promote`, `errors`, `activity` | `workflows.js`, `promote.js`, `errors.js`, `activity.js` | |
| `fleet` | `fleet-health.js` | Called Fleet (formerly Fleet Health). Tabs: Health, Errors, Load, Spend, Models |
| `observe` | `observability.js` | |
| `reliability`, `queues`, `llm-cost`, `insights` | `reliability.js`, `queues.js`, `llm-cost.js`, `insights.js` | `queues` is labelled Workers |
| `containers` | `containers.js` | |
| `agents` | `agents-hub.js` | Tabs over `langgraph.js`, `codelab.js` and `agents.js` |
| `codelab` | `codelab.js` | Mounted with `surface: 'n8n'` |
| `knowledge`, `notes` | `knowledge.js`, `notes.js` | The Harness. Sources, Connectors and Instructions are sections of `knowledge.js` |
| `assistant`, `secrets`, `admin`, `import`, `backup` | same-named files | |
| `settings` | `settings.js` | Tab bodies in `settings-account.js`, `settings-org.js`, `settings-workspaces.js`, `settings-features.js`, `settings-alerts.js`, `settings-modules.js`, `targets.js` |

### Middleware

Five HTTP middlewares are registered in `backend/main.py`. In request order:

1. `session_auth` (`backend/auth/middleware.py`): resolves the session cookie, enforces login in `local` and `cloud` mode, checks CSRF.
2. `no_cache_static`: sets `Cache-Control: no-cache, must-revalidate` on frontend assets.
3. `n8n_read_cache` (`backend/modules/n8n_proxy/cache.py`): a request with `Cache-Control: no-cache` skips the n8n read cache, the response carries `X-AGD-Cache-Age` when cached n8n data was served, and a successful non-GET `/api/*` call drops the cache. It sits inside `session_auth`, so a request refused there (401, CSRF) never reaches it.
4. `feature_gate`: a switched-off feature answers 404 `feature_disabled` on its API prefix (`backend/features.py`, `gate()`).
5. `community_module_identity` (`backend/modules/_runtime/identity.py`): on community-module routes, strips client-supplied `X-AGD-*` headers, enforces the manifest's route policy, injects the trusted identity.

`CORSMiddleware` allows only the origin of `AGD_PUBLIC_URL` plus `AGD_CORS_EXTRA_ORIGINS` (`backend/auth/cors.py`). No wildcard.

The app also carries one app-level dependency, `instance_path_guard` (`backend/workspaces.py`): an `instance_id` path parameter that belongs to another org answers 404.

### n8n read cache

`backend/modules/n8n_proxy/cache.py` holds n8n answers in memory, per instance (instance id, a hash of URL and API key, path, params). It is per process; the image runs one uvicorn worker.

| Read | Fresh | Served while refreshing |
|---|---|---|
| `GET /api/v1/workflows` | 30 s | up to 120 s |
| `GET /api/v1/executions` | 10 s | up to 30 s |
| Fleet health, per instance | 15 s | up to 60 s |

- Failed reads are not stored. Fleet health is stored only when its workflows call, executions call and coverage check were all answered.
- Every n8n write helper in `client.py` drops the cache, as does any successful non-GET `/api/*` call outside `INVALIDATION_EXEMPT` (the errors sync and machine ingest).
- A read that decides a write passes `fresh=True` to `list_workflows` or `list_executions` and skips the cache: promote's target index, the error-handler install check, the errors sync, the per-workflow execution purge, the assistant's and the fleet agents' list tools.
- Callers get a deep copy. The client's list helpers pass `shared=True`, read the cached object in place and build their own rows.
- `AGD_N8N_CACHE=off` disables it. `Cache-Control: no-cache` on a request skips it for that request.

The browser has its own in-memory read cache in `frontend/js/api.js` (`cachedGet`): a revisited view paints its last answer (up to 5 minutes old) and refreshes it when older than 10 s. Writes drop the reads they affect; the errors sync drops them only when it stored something.

## Sign-in and auth modes

`AGD_AUTH_MODE` selects the mode (`backend/auth/mode.py`). Unset or unknown means `edge`.

| Mode | Identity | Notes |
|---|---|---|
| `edge` | Trusted edge-proxy headers or the admin bearer | No accounts. Default. |
| `local` | Accounts in Postgres, password login | One org (`default`). No signup. |
| `cloud` | `local` plus signup, Google, Microsoft and GitHub sign-in, several orgs per user | Not supported in this release: refuses to start unless `AGD_ALLOW_CLOUD_MODE=true`. No plans or billing. |

Spec: `docs/specs/2026-10-24-login-and-auth.md`. User guide: `docs/sign-in.md`.

### Edge mode

`AGD_REQUIRE_AUTH` (default `false`) is the gate for this mode. `require_trusted_request` and `resolve_role()` ignore it in `local` and `cloud` mode, but the community-module identity fallback (`resolve_identity()` in `backend/modules/_runtime/identity.py`) reads it in every mode. The dashboard MCP gate reads it in `edge` mode only since 2026-11-22. Off, `require_trusted_request` (`backend/auth_gate.py`) is a no-op and privileged routes rely on a trusted edge proxy. On, every `/api/*` request outside the open ingest and auth prefixes needs a recognized edge header (`Cf-Access-Authenticated-User-Email`, `X-Forwarded-User`) or `AGD_ADMIN_TOKEN` as `Authorization: Bearer`; the session middleware refuses the rest with 401 (since 2026-11-23, before that only routers carrying the dependency). Edge headers are only safe behind a proxy that strips client-supplied copies. The app logs a warning at startup when the flag is off.

Roles in edge mode (`backend/roles.py`, `resolve_role()`): the admin bearer and any edge identity listed in `AGD_EDGE_ADMINS` are `admin`; any other edge identity is `operator`; with the gate off every caller is `operator` and nobody but the admin bearer is an installation administrator. A start with the gate off needs `AGD_ALLOW_OPEN_EDGE=true` (`backend/startup_checks.py`).

### Local and cloud mode

- **Login gate.** Every `/api/*` request needs a session, the admin bearer, or an internal module-runtime call. Otherwise 401 `login_required`. Exempt prefixes authenticate on their own: `/api/auth/`, `/api/v1/`, `/api/mcp-dashboard`, `/api/otel/v1`, `/api/llm-cost/ingest`, `/api/errors/webhook`, `/api/messages/webhook`, `/api/n8n/events/ingest/` (`OPEN_PREFIXES` in `backend/auth/middleware.py`).
- **Sessions.** Server-side rows behind an opaque cookie (`backend/auth/sessions.py`). Cookie name `__Host-agd_session` when `AGD_PUBLIC_URL` is https, else `agd_session`. Idle and absolute expiry both apply (`AGD_SESSION_IDLE_SEC`, `AGD_SESSION_MAX_SEC`).
- **CSRF.** An unsafe method with a session must carry an `Origin` (or `Referer`) matching the app origin. The SAML ACS and SLO posts are exempt; their XML signature is the proof.
- **Orgs and memberships.** A user belongs to one or more orgs. Org roles: `owner`, `admin`, `member`. Owners and admins are workspace `admin` everywhere. A `member` gets the role on their membership for the requested workspace, else the `*` entry; for the `all` scope, the lowest role across entries (`backend/auth/access.py`).
- **Admin bearer.** `AGD_ADMIN_TOKEN` resolves to `admin` in every mode.
- **Passwords.** Argon2id; PBKDF2 hashes imported from `data/users.json` are rehashed on first login (`backend/auth/passwords.py`). Lockout and per-IP rate limits are in `backend/auth/limits.py`.
- **MFA.** TOTP with ten single-use recovery codes (`backend/auth/mfa.py`). An org with `mfa_required` admits only MFA-enrolled or SSO sessions; others get 403 `mfa_enrollment_required` outside `/api/auth/`.
- **SSO per org.** One IdP record per org, OIDC or SAML (`backend/auth/idps.py`, `oidc.py`, `saml.py`, `sso.py`). Verified email domains (`backend/auth/domains.py`, DNS TXT `_agd-verify.<domain>`), just-in-time provisioning, group-to-role mapping, and `sso_mode = required`, which closes password and social login for the org's verified domains. Client secrets and SAML signing keys are `$NAME` references into the secret store.
- **Social sign-in.** Google, Microsoft, GitHub, cloud mode only (`backend/auth/social.py`).
- **Mail.** `AGD_EMAIL_PROVIDER` = `none`, `smtp` or `resend` (`backend/auth/emails.py`). `none` logs the message so the operator can hand the link over.

Routers mounted directly in `backend/main.py`, outside module discovery: `/api/auth` (`backend/auth/router.py`), `/api/auth/oidc`, `/api/auth/saml`, `/api/auth/oauth`, `/api/orgs` (`backend/auth/orgs_router.py`: settings, members, invites, domains, IdP, API keys, ingest tokens, billing view).

### Boot-time bootstrap

`backend/auth/bootstrap.py` runs on every start in every mode and is idempotent: creates org `default`, imports `data/users.json` into `users`, imports `data/api_keys.json` into `api_keys`, seeds `AGD_EDGE_ADMINS` as owners of `default`, and imports workspace entries from `data/config.json` into the `workspaces` table.

### Route dependencies

- `require_trusted_request` (`backend/auth_gate.py`): in `edge` mode, the `AGD_REQUIRE_AUTH` gate. In `local` and `cloud` mode, a session or the admin bearer, else 401.
- `require_role("viewer" | "operator" | "admin")`: exists in both `backend/roles.py` (returns the role string) and `backend/auth_gate.py` (returns a user dict). Both resolve through `resolve_role()`.
- `current_user` (`backend/auth_gate.py`): the caller as a dict (`username`, `role`, `org_id`, `org_role`, `auth_method`, `source`). Used by the vendored module runtime.
- `current_workspace` (`backend/workspaces.py`): the request's workspace scope.

`docs/modules.md` lists which module uses which.

### API keys and ingest tokens

- **Public API keys** live in the `api_keys` table, hashed (`backend/auth/api_keys.py`). Scopes: `read`, `trigger`, `write:instances`, `write:secrets`, `admin`. The `/api/v1` sub-app checks them through `X-API-Key`.
- **Ingest tokens** are per org, hashed, kinds `webhook` and `otel` (`backend/auth/ingest_tokens.py`). A token names the org an ingest call lands in. The install-wide `AGD_WEBHOOK_TOKEN` and `AGD_OTEL_TOKEN` still work and mean org `default`. With no install token set, a call without a per-org token is refused. `AGD_OPEN_INGEST=true` opens ingest (org `default`), except in cloud mode.

## Workspaces and tenancy

Workspaces are rows in the Postgres `workspaces` table (migration 019), each owned by an org. `backend/workspace_records.py` is the write path; `backend/config.py` keeps a process-wide copy for the synchronous readers (`get_workspaces`, `instance_ids_in`), refreshed on every write. Entries that were in `data/config.json` are imported once at boot; the setting `workspaces_imported` records it.

`backend/workspaces.py` resolves the scope of a request: `?workspace=`, then the `X-AGD-Workspace` header, then `all`. An unknown id, or another org's, is a 400. `scope_filter()` returns the instance ids in scope, or `None` for fleet-wide.

- `edge` mode and the admin bearer: `all` is fleet-wide. The workspace is a view scope.
- `local` and `cloud` mode: a session resolves only its active org's workspaces, a `member` only those on their membership, and `all` means that org's instances.

Instances are rows of `n8n_instances` (one per instance, migration 026), each record carrying `workspace_id`. The table has a generated `workspace_id` column, so a join to `workspaces` gives the org.

### Workspace and active instance in the browser

What a link to a view carries, and what it does not (issue #40):

| | Where it lives | In a shared link |
|---|---|---|
| View and its options | The path and query (`frontend/js/router.js`) | Yes |
| Workspace | `?ws=<id>` on every view URL, `ws=all` for fleet-wide. The browser also stores the last one in `localStorage` (`agd_workspace`) | Yes |
| Active instance, signed-in session (`local` and `cloud` mode) | Cookie `agd_instance`, set by `POST /api/n8n/instances/{id}/activate`. Per browser session, not stored on the server | No |
| Active instance, no session (`edge` mode, admin bearer) | The `active_instance` row of `app_settings`. One value for the install | No, but every user has the same one |
| Installation default instance | The same `active_instance` row. API keys, the dashboard MCP token and error webhooks that name no instance use it. In `edge` mode `activate` writes it. In `local` and `cloud` mode only `POST /api/n8n/instances/{id}/default` does (installation administrator, audited as `instance.default_set`); Settings › Instances shows it and has the **Make default** button | No |

- **Workspace.** `app.js` reads `ws` on load and on every Back, Forward or in-app link. When the user can see that workspace (it is in `GET /api/workspaces`, or it is `all`) it becomes the current one, is stored, and the workspace and instance lists reload in it. An unknown value, another org's workspace or one outside the member's grants is ignored: the current workspace stays and the URL is rewritten to it in place. The value is never sent to the server before that check. A URL without `ws` opens in the stored workspace and gains `ws`. Switching workspace adds a history entry, so Back returns to the workspace before. API calls still send the scope as the `X-AGD-Workspace` header; `ws` is a page URL parameter and the backend does not read it.
- **Active instance.** `session_auth` in `backend/main.py` resolves it for each `/api/*` request of a session: the instance the cookie names, or the installation default when there is no cookie. When that instance no longer exists, is in a workspace the user cannot see, or is outside the request's workspace (the request's workspace is neither `all` nor the instance's own), the request uses the first instance the user can see in the request's workspace. It has no active instance only when there is none. The fallback never reaches an instance the user cannot see. The cookie has no expiry, so it lasts until the browser session ends. Two users, or one user in two browsers, each have their own.
- **When the cookie is cleared.** On sign-out (logout, password reset, SAML single logout), on `POST /api/auth/org`, and when the caller removes the instance it names. A cookie that names a removed instance, or one the caller cannot see (another user removed it, or the session moved to another org), is cleared on the response to the next `/api/*` request. A selection that is only outside the current workspace is kept.
- **What a recipient sees.** The same view, options and workspace as the sender. The instance is the recipient's own: views that read the whole workspace (Fleet, Workers) match; views bound to the active instance (Workflows, a `/workflows/<id>` link, Insights) show the recipient's instance, or the first one they can see in the link's workspace when theirs is outside it.

## Feature switches

`backend/features.py` defines a catalog of features (id, views, settings tabs, API prefixes, widgets) and five profiles: `agency`, `msp`, `enterprise`, `builder`, `everything` (the default). State is the `feature_flags` table: a `profile` row and one `overrides.<feature id>` row per override. Core features cannot be switched off. A feature with unmet `requires` is off. Four switches have no prefix and are checked in the route with `features.require()` or in the MCP mount: `log_streaming`, `external_secrets`, `sso_ldap`, `dashboard_mcp`.

A disabled feature has two effects: the `feature_gate` middleware answers 404 on its API prefixes (ingest paths listed in `api_allow` stay open), and `GET /api/status` returns the map the frontend uses to hide views, settings tabs and widgets. The `features` module exposes `/api/features` for reading and changing the state.

## Module discovery

Every module directory under `backend/modules/` may ship a `manifest.json` (`backend/module_registry.py`, class `ModuleManifest`). A built-in without one gets a minimal manifest synthesized from the directory name (`synthesize_builtin_manifest()`).

Fields that drive behavior:

- `routes_prefix`: declared for the audit trail. The FastAPI prefix is set on the module's own `APIRouter(prefix=...)`.
- `min_app_version`: compared against the module contract version (see below). An incompatible module is registered with status `incompatible` and never imported.
- `secrets_required`: a list of `{key, description, required}`. A missing required secret sets status `missing_secrets` without blocking load.
- `frontend`: an optional `nav` entry (`label`, `icon`, `view`) plus optional `views` and `scripts`.
- `capabilities`, `routes`, `contributes`: used by community modules. `capabilities` is what the installer's AST scanner checks the code against; `routes` raises the minimum role on route patterns; `contributes` feeds host panes (`fleet_health`, `dashboard_cards`).

`backend/modules/__init__.py:register_modules()` walks `backend/modules/` (source `builtin`, directories starting with `_` skipped), imports each package, and calls `app.include_router(mod.router)` when the package exposes `router`. A built-in with no `router` is imported and skipped; it does not appear in the registry. A built-in that fails to import is registered as `failed` and logged at ERROR.

It then installs any bundled modules named in `AGD_BUNDLED_AUTO_INSTALL`, and walks `data/modules/` (source `community`), installed through `POST /api/modules/install` (`backend/modules/modules/router.py`). A community module without a valid `manifest.json` is skipped and logged; one without a `router` is registered as `failed`.

Two built-ins are mounted outside this path, in `backend/main.py`: `public_api` as a FastAPI sub-app at `/api/v1` (own docs at `/api/v1/docs`), and the `dashboard_mcp` streamable-HTTP MCP app at `/api/mcp-dashboard`.

**Adding a module:** create `backend/modules/<id>/`, add a `manifest.json` with at least `id` and `name`, export `router = APIRouter(...)` from `__init__.py`, and restart.

### Module contract version

`tool.agency.module_api_version` in `pyproject.toml` (value `0.6.0`) is the AgeniusDesk CE version whose module contract this build implements. `module_registry.is_compatible()` compares a manifest's `min_app_version` against it, not against the app version (`0.1.0`). If the key is absent the app version is used. The installer applies the same check at inspect and install time, and registration applies it at boot.

### Isolation modes

Community modules run under one of three modes, resolved by `_isolation_mode()`: the `AGD_MODULE_ISOLATION` env var if set, else the `module_isolation` setting (`app_settings`), else `container`.

- `in_process`: imported into the FastAPI process for explicitly trusted code.
- `subprocess`: runs trusted code in a child process, reverse-proxied by the host (`_runtime/supervisor.py`, `_runtime/proxy.py`). The worker entrypoint is `agd_module_worker/` at the repo root and imports nothing from `backend`.
- `container`: runs in its own Docker container by default (`_runtime/containers.py`).

Both worker modes talk back to the app over a capability bridge started in the lifespan before the workers are spawned (`_runtime/bridge.py`). It binds `127.0.0.1` in `subprocess` mode and `0.0.0.0` in `container` mode, where workers reach it over the shared Docker network.

## Storage

`backend/db.py` owns a Postgres connection pool over asyncpg and exposes an aiosqlite-shaped API (`execute`, `fetch`, `fetch_all`, `fetch_one`, `?` placeholders, `.rowcount`, `.lastrowid`) so inherited call sites did not need a rewrite. `transaction()` pins one connection; `execute("BEGIN")` on the pool does nothing useful. `backend/database.py` is the front door: `get_db()` opens the pool and applies migrations on first use.

Numbered SQL files under `backend/migrations/` (`000_baseline.sql` through `031_template_projects.sql`, each from 001 on with a matching `NNN_rollback.sql` for manual use) apply in order via `run_migrations()`, tracked in `schema_migrations`. Each migration runs in one transaction.

| Migrations | Adds |
|---|---|
| 000 to 008 | Baseline (`errors`, `messages`, `agent_runs`, `langgraph_runs`, `knowledge_sources`, `notification_routes`, `metric_snapshots`), notes index, promotion ledger, `module_installs`, `n8n_events` |
| 009 | `otel_spans`, `otel_instance_map` |
| 010, 014 | `llm_cost_*`, model lifecycle (`llm_model_refs`, `llm_model_lifecycle`, `llm_lifecycle_overrides`) |
| 011 | `ticket_sink_state` |
| 012 | `reliability_*`, `consumption_*` |
| 013 | `alerts`, `workflow_owners`, `alert_destinations`, `alert_subscriptions`, `alert_automation_settings`, `alert_notifications` |
| 015 to 018 | Accounts: `users`, `user_emails`, `identities`, `orgs`, `memberships`, `org_domains`, `idps`, `invites`, `sessions`, `auth_tokens`, `saml_assertion_ids`, `recovery_codes`, `api_keys`, `login_attempts`, `sso_pending` |
| 019 | `workspaces`, `ingest_tokens`, `org_id` on rows that ingest writes |
| 020, 022 | `queue_samples`, `worker_samples` |
| 021 | Data fix: clears cost fields on n8n agent spans |
| 023 to 025 | Data fixes: retire the `billing` org role, revoke SSO sessions and bearer links issued before the domain checks, clear stored colours that are not plain CSS |
| 026 | State stores: `state_versions`, `n8n_instances`, `app_settings`, `assistant_settings`, `feature_flags`, `mcp_servers`, `secret_store`, `secret_scopes`, `docker_hosts`, `k8s_clusters`, `module_endpoints`, `credential_mirrors` |
| 027 to 031 | Workflow templates: `instance_groups`, `workflow_templates`, versions, `template_links`, rollouts; parameters, rollout exclusion, bundles, project targets |

One table is created outside migrations: `telemetry_events`, by `backend/modules/telemetry/recorder.py`.

### State stores

What used to be `data/config.json`, `data/secrets.json` and five smaller JSON files is a set of state stores (`backend/state_store.py`, migration 026, spec `docs/specs/2026-11-24-state-stores-to-postgres.md`). Each store is one table with one row per record:

| Table | One row per |
|---|---|
| `n8n_instances` | instance (with `workspace_id`, `runtime`, `topology`, `deploy_ref`, optional `queue` overrides) |
| `secret_store`, `secret_scopes` | secret name |
| `mcp_servers` | MCP server |
| `feature_flags` | the profile, and each feature override |
| `assistant_settings` | assistant setting |
| `app_settings` | remaining setting: `active_instance`, `theme`, `backups`, `module_isolation`, `langgraph`, `_migrations` and so on |
| `docker_hosts`, `k8s_clusters` | Docker host, cluster |
| `module_endpoints`, `credential_mirrors` | pinned module endpoint, mirrored credential |

- The accessors in `backend/config.py` stay synchronous. They read a process cache and write through a bridge thread that owns a small asyncpg pool, so a write is committed when the call returns.
- Every mutation is a row write in one transaction. Two requests that change different records both keep their change. Two that change the same record are last write wins on that record; instance, MCP server, host and cluster edits merge fields under a row lock.
- `load_config()` and `save_config()` still exist. A document from `load_config()` remembers what it was built from, and `save_config()` writes only the rows that differ.
- Each write bumps the store's row in `state_versions`. Every replica checks those rows at most every `AGD_STATE_SYNC_SEC` seconds (default 2) and reloads what changed.
- Secret values are stored as `fernet:<token>` or as `$NAME` references, exactly as they were in the files.
- Without a database (a unit test, a script) the stores read and write the old JSON files, under a process lock and with an atomic replace.

Files under `data/`:

- `.secret_key`: the encryption key, generated on first run unless `SECRET_KEY` is set in the environment. Losing it makes every encrypted value unrecoverable. With more than one replica, set `SECRET_KEY` instead.
- `<name>.json.imported-<date>`: the JSON files as they were when they were imported. Not read.
- Per-module files (template state, the module tree and its lock, backups, the notes vault): see `docs/modules.md`.

Secret resolution (`_resolve_secret_ref` in `backend/config.py`): `$NAME` checks the process environment first, then the secret store. At boot the lifespan calls `infisical_client.hydrate_env()` to load Infisical secrets into the environment without overwriting values already set.

## Per-instance capability record and owner-session transport

`backend/n8n_capabilities.py` sends one GET to each of a fixed set of n8n public API endpoints per instance (projects, variables, insights summary, roles, log streaming, OTel settings, security policy, source control, data tables) and stores which ones answered. Modules read that record to pick the licensed path or the Community path.

`backend/n8n_session.py` logs in with a stored owner login (`POST /rest/login`), keeps the cookie per instance, and logs in again once on a 401. It refuses any non-GET call to `/rest/workflows`, `/rest/credentials` or `/rest/executions`, because writes through `/rest` land as drafts, never in the runtime. `backend/n8n_keys.py` uses that session to mint a scoped API key for n8n Agency itself, since n8n freezes a key's scopes at mint time. The raw key is stored encrypted on the instance record and never returned or logged.

`backend/n8n_topology.py` is the runtime-independent shape of an instance (`Topology`) and the single env mapping (`env_for`) used by both runtimes.

## Runtimes

`docker_mgr` manages Docker containers and multi-container n8n bundles on the local daemon and on registered remote hosts (TCP with client TLS, or an SSH tunnel). It needs `/var/run/docker.sock` mounted for the local host. No base compose file mounts it; each has an overlay, opt-in for `docker-compose.yml` and on by default in the two `deploy/` packages (see Docker socket in `docs/security.md`). Without the socket the module's routes answer 503 or `reachable: false` and nothing fails at start.

The dashboard container joins bundle networks itself (`backend/modules/docker_mgr/self_network.py`), so a bundle's Redis and worker health ports answer by container name. The deployer calls `join()` after creating a bundle network, and `rejoin_all()` runs at boot so a recreated dashboard container rejoins every `agd-bundle-*-net` network. A join is refused when a name on that network would shadow the dashboard's own database host. Local Docker host only.

`k8s_mgr` deploys n8n onto registered Kubernetes clusters through the official n8n Helm chart and drives `helm upgrade`, rollback, uninstall, adopt and release status. It needs `helm` and `kubectl` in the image.

## Background work

Started and stopped from the lifespan in `backend/main.py`. Three mechanisms.

### LeaderLoop (`backend/jobs.py`)

One process takes a Postgres advisory lock on a pooled connection and runs the job every `tick_sec`. Other processes retry the lock every 30 s. All state is read from Postgres, so a second process or a restart changes nothing a reader sees.

| Loop | File | Tick | Does |
|---|---|---|---|
| `queues-collect` | `backend/modules/queues/collector.py` | `AGD_QUEUE_TICK_SEC`, default 5 s, floor 1 s | Samples every queue-mode instance, judges `backlog` and `starved`, broadcasts `queues:sample`, prunes samples hourly |
| `alert-delivery` | `backend/modules/alerts/delivery.py` | 15 s | Runs the failure-incident tick, delivers due notifications, sweeps the outbox hourly. Skipped while feature `alerts` is off |
| `reliability-scan` | `backend/modules/reliability/scan.py` | 60 s | Starts a scan when the last one finished more than 3600 s ago. Skipped while feature `reliability` is off |
| `consumption-refresh` | `backend/modules/insights/consumption.py` | 15 min | Refreshes the consumption meter per instance |
| `template-drift` | `backend/modules/n8n_templates/drift.py` | `AGD_TEMPLATE_DRIFT_SEC`, default 600 s, floor 60 s | Re-checks every template copy, stores its sync status, opens and closes drift alerts. Skipped while feature `templates` is off |
| `llm-pull` | `backend/modules/observability/pull.py` | `AGD_LLM_PULL_INTERVAL_SEC`, default 300 s, floor 60 s | Runs the execution-history backfill for instances named in `AGD_LLM_PULL_INSTANCES`. Not started when that list is empty |

### LLM Cost hub (`backend/modules/llm_cost/hub.py`)

Its own advisory-lock loop, not a `LeaderLoop`. One process polls the configured spend sources, evaluates alerts, runs the model lifecycle cycle and prunes history. Started only when `AGD_LLM_COST_ENABLED` is true (the default).

### Interval scheduler (`backend/scheduler.py`)

A single in-process asyncio loop with a 30 s tick. Jobs register an interval and an enabled flag as callables read on every tick. One job is registered: scheduled workflow backups (`backend/modules/backups/router.py`, `register_job()`). No leader election: run one dashboard replica when backups are enabled.

### Other tasks

- **n8n_events retention** (`backend/modules/n8n_events/retention.py`): prunes at startup, then every 6 hours, events older than `AGD_N8N_EVENTS_RETENTION_DAYS` (default 30; `0` keeps everything).
- **Price book refresh** (`backend/pricing.py`): one task at boot, refreshes when the cached book is older than `AGD_PRICEBOOK_REFRESH_HOURS`.
- **Bundle network rejoin**: one task at boot (see Runtimes).
- **Slack Socket Mode** (`backend/modules/agent_chat`): started at boot, a no-op unless `SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN` are set. Needs the `slack` extra (slack-bolt), which the image installs; without it the start logs a warning and Slack stays off.
- **OTLP span pruning** happens inline on ingest (`backend/modules/observability/ingest.py`), by age (`AGD_OTEL_RETENTION_HOURS`) and row cap (`AGD_OTEL_MAX_SPANS`).
- **Health** has no poller. Per-role readiness is computed on demand by `GET /api/n8n/instances/{id}/health` (`backend/modules/health/roles.py`).
- **Agent runs, deploys, reliability manual scans** start from an API call and run as `asyncio` tasks in-process.

## Models and request rules

Two places hold everything the app knows about a model.

- **Which model.** `backend/model_defaults.py` holds the ids the app picks for itself: the default per assistant provider, the fast and the default Claude model for agents, the OpenAI reviewer. Every backend default imports from it. The UI holds no copy: it reads `GET /api/assistant/model-defaults` and the `default` field of `GET /api/assistant/models`. The suggestion lists a picker shows when a provider's live model list cannot be read are in `backend/modules/assistant/providers.py` and reach the UI through the same route.
- **How to call it.** `MODEL_FAMILIES` in `backend/modules/assistant/providers.py` has one row per model family: whether it takes `temperature`, the output cap, whether reasoning counts toward that cap, the effort to send, whether it accepts a forced tool choice, which OpenAI API it needs, and how to ask it for structured output. `model_capabilities(model)` returns the row.

Three agent stacks stay (decision of 2026-11-24). Each builds its request from the table:

| Stack | Where the table is read |
|---|---|
| Assistant chat, hand-rolled HTTP client | `assistant/providers.py` payload builders |
| Tool-free completion for modules (host bridge) and the Agent Builder assist | `assistant/completion.py`, `agents/builder.py` |
| LangGraph fleet | `langgraph_agent/runner.py` `chat_model_kwargs` |
| Pydantic AI agents | `agents/pydantic_runner.py` `model_settings_for` |

The vendored graph package `langgraph_agent/agent/` cannot import `backend.*`. The runner hands it the row as plain data in the chat model's `metadata` (a tracing field, never sent to the provider), and `agent/structured.py` reads the structured-output method from there. Claude 5 models get `method="json_schema"`, which sends a schema in `output_config.format` and no forced tool. A graph that calls `with_structured_output` itself, such as an operator's workspace agent, still works on those models: the runner sets adaptive thinking, so LangChain binds the tool unforced.

Two copies exist by contract, because the code cannot import the table:

- `langgraph_agent/agent/studio.py` (the `langgraph dev` entry point) carries the row of its one default model.
- `modules/youtube-research/llm.py` (a bundled module, isolated from the host) carries a short table of its own.

`tests/test_llm_rule_drift.py` compares both to the table, checks every stack against it for each family, and fails when a file that builds a request sets a model-rule parameter outside the function that reads the table. Not covered by the table: the API a Pydantic AI agent's own model string selects (`openai:` is chat completions), and prices (`backend/pricing.py`).

## Product name and identifiers

The product is n8n Agency. Every string a user, a log reader or a third party sees says so: page text, notification and alert text, prompts and tool descriptions sent to a model, the `X-Title` header sent to OpenRouter, the `User-Agent` and MCP client name (`n8n-agency`), OpenAPI titles, the label of the API key and of the log streaming destination created on n8n, and the output of the install scripts.

These identifiers keep the old name, because renaming one breaks stored data, a running deployment or a published address:

| Identifier | Where |
|---|---|
| `ageniusdesk:` | Browser storage keys |
| `ageniusdesk.*`, `ageniusdesk.io/release` | Container labels and Kubernetes labels; `app.kubernetes.io/managed-by: ageniusdesk` |
| `window.AgeniusDesk` | The bridge object a module's UI calls |
| `Global Error Handler → AgeniusDesk` | Name of the workflow installed on n8n, matched by name |
| `AGENIUSDESK_URL` | Env name the installed error handler reads on n8n |
| `ageniusdesk-dashboard` | Name of the dashboard's MCP server, stored in client configs |
| `ageniusdesk-agent.py` | File name of the Claude Code hook under `~/.claude/hooks/` |
| GitHub URLs, `ageniusdesk.com` addresses | Published addresses |
| `"author": "AgeniusDesk"` in module manifests | Who wrote the module; not shown in the UI |
| "AgeniusDesk CE" | The upstream product, where the text means it |
| Image and compose project names, `AGD_*` env | Deployment identifiers |

`tests/test_product_name.py` scans `backend`, `frontend`, `modules`, `install` and `deploy` and fails when the old name appears in a visible string outside this list. Comments and module docstrings are not scanned.

## Audit sink

`backend/audit.py` is a single Python logger, `agd.audit`, not a database table. Each line is `EVENT actor=... org=... scope=... outcome=...` followed by a JSON tail. Every value passes through `scrub()`, which redacts secret-looking keys and truncates long values. Actor, workspace scope and org are carried in context variables (`with_actor`, `set_scope`, `set_org`), so deep call sites record who is responsible without a `user` parameter on every function. The auth middleware sets the org once per request; `current_workspace` sets the scope.
