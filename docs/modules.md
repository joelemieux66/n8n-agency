Last updated: 2026-11-24

# Module reference

41 modules live under `backend/modules/` (42 directories including `_runtime`, which is discovery and isolation infrastructure, not a module). Each is a self-contained feature area. Most ship an HTTP router; a few are libraries or register side effects on import.

## How discovery works

A module directory may ship a `manifest.json` (`backend/module_registry.py`, class `ModuleManifest`). A built-in without one gets a minimal manifest synthesized from its directory name. `backend/modules/__init__.py:register_modules()` walks `backend/modules/` (source `builtin`), imports each package, and calls `app.include_router(mod.router)` when the package exports `router`. It then walks `data/modules/{id}/` (source `community`, installed through `POST /api/modules/install`).

- A module whose `min_app_version` exceeds the module contract version (`tool.agency.module_api_version` in `pyproject.toml`, value `0.6.0`) is registered as `incompatible` and never imported.
- A module missing a declared required secret is registered as `missing_secrets` and still loaded.
- A built-in with no `router` is imported and skipped. It does not appear in the registry or in `GET /api/modules`.

Manifest fields beyond `id`, `name`, `description`: `routes_prefix` (declared prefix, for the audit trail; the router's own `prefix=` is what FastAPI mounts), `min_app_version`, `secrets_required` (list of `{key, description, required}`), `frontend.nav` (`{label, icon, view}`), and for community modules `capabilities`, `routes` (minimum role per route pattern) and `contributes` (`fleet_health`, `dashboard_cards`).

Built-ins without a manifest: `agent_chat`, `execution_contracts`.

Built-ins without a discovered router:

| Module | Why |
|---|---|
| `execution_contracts` | Shared library, imported by other modules |
| `health` | Library (`roles.py`), served through `n8n_proxy` |
| `webhooks` | Placeholder, `__init__.py` only |
| `public_api` | Mounted by `backend/main.py` as a FastAPI sub-app at `/api/v1` |

## How to add a module

Create `backend/modules/<id>/`, add a `manifest.json` with at least `id` and `name`, export `router = APIRouter(prefix="/api/<id>", ...)` from `__init__.py`, and restart. For a community module, use the same shape under `data/modules/<id>/` and install it from Settings > Modules or `POST /api/modules/install`. First-party optional modules live in `modules/` at the repo root (`modules/README.md`, scaffold in `modules/_template/`).

If the module should be switchable, add a `Feature` entry with its API prefix to `CATALOG` in `backend/features.py`.

## Auth on routers

Three layers apply before a module route runs. `docs/architecture.md` has the detail.

1. **Session middleware** (`backend/auth/middleware.py`). In `local` and `cloud` auth mode every `/api/*` request needs a session or the admin bearer, except the open ingest prefixes. In `edge` mode with `AGD_REQUIRE_AUTH=true` the same paths need an edge identity header or the admin bearer; with the flag off it does nothing without a session cookie. So a router listed below as "no dependency" is open in `edge` mode with `AGD_REQUIRE_AUTH` off, requires an edge identity or the admin bearer with it on, and requires a signed-in user of any role in `local` and `cloud` mode.
2. **Feature gate** (`backend/features.py`). A switched-off feature answers 404 on its API prefixes.
3. **Route dependencies**:
   - `require_trusted_request` (`backend/auth_gate.py`): the `AGD_REQUIRE_AUTH` gate in `edge` mode; a session or the admin bearer in `local` and `cloud` mode.
   - `require_role("viewer" | "operator" | "admin")` (`backend/roles.py`, `backend/auth_gate.py`): role check. In `local` and `cloud` mode the role comes from the session's org membership for the requested workspace.
   - `current_workspace` (`backend/workspaces.py`): resolves the workspace scope. Marked "workspace-scoped" below.
   - `webhook_guard` (`backend/webhook_guard.py`): `AGD_WEBHOOK_TOKEN` or a per-org ingest token, plus a per-IP rate limit (`AGD_INGEST_RATE`).
   - `verify_api_key` / `require_scope` (`backend/modules/public_api/auth.py`): `X-API-Key` against the `api_keys` table.

A common pattern in newer routers: `_READ = [require_trusted_request, require_role("viewer")]`, `_WRITE = [require_trusted_request, require_role("operator")]`. Written below as "viewer reads, operator writes".

---

## Fleet

### n8n_proxy (`/api/n8n`)

| | |
|---|---|
| Description | Proxy to the n8n REST API: instances, workflows, executions, users, import and export. Also `GET /fleet/health`, per-instance topology, capabilities, health, key minting and rotation |
| Auth | `require_trusted_request` on the whole router. `require_role("operator")` on key mint and rotate, capability refresh, workspace assignment, assistant probe and rename. Instance lists and creation are workspace-scoped |
| Storage | Postgres `n8n_instances` (one row per instance) and `app_settings` (`active_instance`). Workflow, execution and fleet health reads pass through an in-memory cache (`cache.py`, see `architecture.md`) |
| Key files | `router.py`, `client.py`, `cache.py`, `coverage.py` |

### n8n_events (`/api/n8n/events`)

| | |
|---|---|
| Description | n8n log-streaming ingest. Per instance: push events from a licensed instance, or the poll path elsewhere. Sidebar entry Activity |
| Auth | `POST /ingest/{instance_id}`: per-instance bearer minted when the destination was registered, no session. Other routes: viewer reads, operator writes, workspace-scoped. Switching an instance to push needs the `log_streaming` feature switch (`features.require()`, 404 `feature_disabled` when off) |
| Storage | Postgres `n8n_events` (migration 008). Per-instance source settings (`event_source`, `events_token`, `events_destination_id`) on the instance record (Postgres `n8n_instances`) |
| Background | Retention task: prunes at startup and every 6 hours by `AGD_N8N_EVENTS_RETENTION_DAYS` (default 30) |
| Key files | `router.py`, `n8n_api.py`, `retention.py`, `store.py` |

### errors (`/api/errors`)

| | |
|---|---|
| Description | n8n workflow error ingestion, grouping and the global error handler workflow (template, status, install) |
| Auth | `POST /webhook`: `webhook_guard`. Handler template and status: `require_trusted_request`. Handler install: `require_role("operator")`. List, grouped, delete, clear and sync: no role dependency; lists are workspace-scoped |
| Storage | Postgres `errors` (rows carry `instance_id` and `org_id`) |
| Key files | `router.py`, `collector.py` (stores, broadcasts `error` on the WebSocket, hands off to `ticket_sink`) |

### health

| | |
|---|---|
| Description | Per-role readiness for a managed n8n instance on any runtime: Docker bundle or compose containers, Kubernetes Deployments, external `/healthz` |
| Auth | No router |
| Storage | None |
| Key files | `roles.py`. Served through `GET /api/n8n/instances/{id}/health` in `n8n_proxy` |

### queues (`/api/queues`)

| | |
|---|---|
| Description | Workers view. Queue depth, worker readiness and Redis health for queue-mode instances. Three read paths: n8n Prometheus metrics, Redis direct (read-only RESP probe), worker health. Docker workers are probed on their health port; Kubernetes workers are read from pod phase and Ready condition with the Deployment's desired count, restarts and start time |
| Auth | Viewer reads; operator for `POST /instances/{id}/sample` and `PUT /instances/{id}/config`. Workspace-scoped |
| Storage | Postgres `queue_samples`, `worker_samples` (migrations 020, 022). Operator overrides and thresholds under `queue` on the instance record (Postgres `n8n_instances`). Retention `AGD_QUEUE_SAMPLES_RETENTION_DAYS` (default 7) |
| Background | `queues-collect` LeaderLoop, `AGD_QUEUE_TICK_SEC` (default 5 s). Raises `backlog` and `starved` alerts through `alerts.findings.raise_system` (kind `queue`). Broadcasts `queues:sample` |
| Key files | `router.py`, `collector.py`, `paths.py`, `redis_probe.py`, `store.py`, `constants.py`; guide `docs/workers-and-queues.md`; spec `docs/specs/2026-10-15-workers-and-queues.md` |

### observability (`/api/otel`)

| | |
|---|---|
| Description | Observe. OTLP trace receiver (protobuf or JSON), per-execution trace reads, AI node cost, silent-failure detection with a dead-man's switch, instance attribution, trace backfill from execution history, and a scheduled pull of model usage for instances that export no traces |
| Auth | `POST /v1/traces`: route guard `_ingest_guard` (404 unless `AGD_OTEL_ENABLED`; `AGD_OTEL_TOKEN` or a per-org `otel` ingest token; rate limit `AGD_OTEL_INGEST_RATE`; body cap `AGD_OTEL_MAX_BODY_BYTES`). Other routes: viewer reads, operator for pricing refresh and backfill run. Workspace-scoped |
| Storage | Postgres `otel_spans`, `otel_instance_map` (migration 009; `org_id` added in 019). Pruned on ingest by `AGD_OTEL_RETENTION_HOURS` and `AGD_OTEL_MAX_SPANS` |
| Background | `llm-pull` LeaderLoop (`pull.py`): runs the backfill for instances in `AGD_LLM_PULL_INSTANCES` every `AGD_LLM_PULL_INTERVAL_SEC` (default 300 s). Not started when the list is empty. Status at `GET /pull/status`. Health and cost enrichment run as tasks per ingested trace. Silent failures are written as `errors` rows |
| Key files | `router.py`, `ingest.py`, `storage.py`, `health.py`, `cost.py`, `genai.py`, `instance_map.py`, `backfill.py`, `pull.py`, `export.py` |

### reliability (`/api/reliability`)

| | |
|---|---|
| Description | Per-workflow daily history judged against its own past. Four finding kinds: stopped running, failing more, running hot, keeps failing. History comes from pushed events or from n8n's `/executions` |
| Auth | Viewer reads; operator for dismiss, undismiss and `POST /scan`. Workspace-scoped |
| Storage | Postgres `reliability_daily_rollup`, `reliability_daily_coverage`, `reliability_findings`, `reliability_dismissals`, `reliability_scans` (migration 012) |
| Background | `reliability-scan` LeaderLoop, 60 s tick, scans when the last scan finished more than 3600 s ago. A finding opening or clearing raises or clears an alert (`alerts/findings.py`) |
| Key files | `router.py`, `scan.py`, `detectors.py`, `rollup.py`, `series.py`, `store.py`, `constants.py`; spec `docs/specs/2026-09-28-reliability-findings.md` |

### alerts (`/api/alerts`)

| | |
|---|---|
| Description | Alerts with a lifecycle. Sources: failure incidents for workflows that opted in, reliability findings, queue conditions, model lifecycle. Routed to workflow owners, watches (subscriptions) and the catch-all. Delivered to Slack, Discord and signed webhooks, one record per delivery |
| Auth | Viewer reads; operator for per-workflow settings, acknowledge, snooze and owners; admin for destinations, the catch-all, subscriptions, the delivery log and `POST /deliver`. Per-workflow routes are workspace-scoped |
| Storage | Postgres `alerts`, `workflow_owners`, `alert_destinations`, `alert_subscriptions`, `alert_automation_settings`, `alert_notifications` (migration 013) |
| Background | `alert-delivery` LeaderLoop, 15 s tick: failure-incident tick, due deliveries, hourly outbox sweep. Retry backoff 1 min, 5 min, 30 min, 2 h, 12 h; the sixth failure is dead |
| Key files | `router.py`, `incidents.py`, `findings.py`, `routing.py`, `render.py`, `delivery.py`, `signing.py`, `store.py`, `constants.py`; spec `docs/specs/2026-09-28-alert-routing.md` |

### insights (`/api/insights`)

| | |
|---|---|
| Description | Execution analytics (success rates, busiest workflows, error trends) and the consumption meter: successful executions against an allowance, per instance, workspace or fleet |
| Auth | `GET ""` and `POST /refresh`: no dependency. `/consumption/*`: viewer reads, operator for allowances and refresh, workspace-scoped |
| Storage | Analytics: 5-minute in-memory cache in `aggregator.py`, no table. Consumption: Postgres `consumption_allowances`, `consumption_snapshots`, `consumption_buckets` (migration 012) |
| Background | `consumption-refresh` LeaderLoop, 15 min |
| Key files | `router.py`, `aggregator.py`, `consumption.py`; spec `docs/specs/2026-09-28-consumption-meter.md` |

### llm_cost (`/api/llm-cost`)

| | |
|---|---|
| Description | LLM provider spend and quota. Source types: Anthropic admin, OpenAI admin, OpenRouter, generic JSON endpoint, local Claude Code logs, workstation push, and a demo source behind `AGD_LLM_COST_DEMO`. History, alerts, spend attributed to n8n traces and agent runs, a price book, optional MQTT publishing, and model lifecycle (which models workflows use and when providers retire them) |
| Auth | `POST /ingest`: per-device bearer token only. `GET /forwarder/{name}`: no dependency (serves the forwarder scripts). Everything else: viewer reads, operator writes. Attributed and lifecycle reads are workspace-scoped |
| Storage | Postgres `llm_cost_sources`, `llm_cost_snapshots`, `llm_cost_push`, `llm_cost_devices`, `llm_cost_quota_samples`, `llm_cost_spend_samples`, `llm_cost_events`, `llm_cost_alert_state`, `llm_cost_settings` (migration 010); `llm_model_refs`, `llm_model_lifecycle`, `llm_lifecycle_overrides` (migration 014). Sources hold `$SECRET` references only |
| Background | The hub (`hub.py`): its own Postgres advisory-lock loop, one polling process. Polls sources, evaluates alerts, runs the lifecycle cycle, prunes. Started when `AGD_LLM_COST_ENABLED` is true (default). Lifecycle alerts go through `alerts.findings.raise_system` (kind `cost`) |
| Key files | `router.py`, `hub.py`, `store.py`, `models.py`, `alerts.py`, `attributed.py`, `mqtt.py`, `providers/`, `lifecycle/`; guide `docs/llm-cost.md`; specs `docs/specs/2026-09-25-llm-cost.md`, `docs/specs/2026-10-01-model-lifecycle.md`, `docs/specs/2026-11-22-llm-spend-per-instance.md` |

### n8n_templates (`/api/templates`)

| | |
|---|---|
| Description | Versioned workflow templates rolled out to instances and groups, with customer parameters and credentials per copy, sync status, diffs, merge, drift alerts and rollback |
| Auth | `require_trusted_request` and viewer on the router, operator on writes. The instance role on top varies by route: viewer on the source to create or publish, viewer on each member for groups, operator on each target for rollouts and copy writes, operator on the source and every copy to delete a template. Rows are held to the org. Badges, summary, instances, a template's copies and rollouts follow the selected workspace; the template and group lists are org-wide, narrowed for a member held to some workspaces (see `api-reference.md`) |
| Storage | Postgres tables of migrations 027 and 028; writes recorded in `promotion_runs` |
| Key files | `router.py`, `service.py`, `storage.py`, `params.py`, `diff.py`, `fingerprint.py`, `drift.py`; guide `docs/templates.md` |

### n8n_promote (`/api/promote`)

| | |
|---|---|
| Description | Promote workflows between registered n8n instances with a credential-mapping preflight, a run ledger and rollback |
| Auth | `require_trusted_request` on the whole router. Run lists are workspace-scoped |
| Storage | Postgres `promotion_runs`, `promotion_run_items` (migration 004) |
| Key files | `router.py`, `promote.py`, `storage.py` |

### backups (`/api/backups`)

| | |
|---|---|
| Description | Scheduled per-instance workflow snapshots with retention and an optional S3-compatible offsite copy |
| Auth | `require_role("operator")` on every route. The list is workspace-scoped |
| Storage | `data/backups/<instance_id>/<stamp>.json`. Settings in Postgres `app_settings`, key `backups` |
| Background | One job on the interval scheduler (`backend/scheduler.py`), registered by `register_job()` in `router.py`. Interval and enabled flag come from the settings |
| Key files | `router.py`, `service.py`, `remote.py`; guide `docs/backups.md` |

### ticket_sink (`/api/ticket-sink`)

| | |
|---|---|
| Description | Files one PSA ticket per error group through an itops-mcp tool plane: create on a new group, throttled reply on recurrence, a new ticket referencing the old one once it is closed. Off unless `AGD_TICKET_SINK_ENABLED` |
| Auth | `require_role("viewer")` on status and mappings (workspace-scoped). `require_role("operator")` on `POST /test-fire` |
| Storage | Postgres `ticket_sink_state` (migration 011). Config from env: `ITOPS_MCP_URL`, `AGD_TICKET_SINK_CLIENT_ID`, `AGD_TICKET_SINK_REPLY_INTERVAL_MIN`; token secret `ITOPS_MCP_TOKEN` |
| Key files | `service.py` (called as a task from `errors/collector.py`), `mcp_client.py`, `router.py` |

### workspaces (`/api/workspaces`)

| | |
|---|---|
| Description | Workspaces: named scopes over instances, owned by an org. A view scope in `edge` mode; in `local` and `cloud` mode a session sees only its active org's workspaces, and a member only those on their membership. The manifest description still says "not a security boundary" |
| Auth | `GET`: no role dependency, filtered to what the caller may see. `POST`, `PUT`, `DELETE`: `require_role("operator")`, audited |
| Storage | Postgres `workspaces` (migration 019), written through `backend/workspace_records.py`. Delete archives the row. Entries that were in `config.json` (now `app_settings`, key `workspaces`) are imported once at boot |
| Key files | `router.py`. Scope resolution is `backend/workspaces.py`; role and visibility are `backend/auth/access.py` |

### webhooks

| | |
|---|---|
| Description | Placeholder for n8n webhook discovery. Not implemented |
| Auth | No router |
| Storage | None |
| Key files | `__init__.py`, `manifest.json` |

---

## Enterprise n8n

These drive features on licensed n8n instances over the owner-session transport (`backend/n8n_session.py`).

### n8n_vault (`/api/n8n/secret-providers`)

| | |
|---|---|
| Description | External Secrets provider connections on licensed n8n instances |
| Auth | Viewer reads, operator writes, workspace-scoped. Creating a connection needs the `external_secrets` feature switch |
| Storage | None of its own |
| Key files | `router.py` |

### n8n_projects (`/api/workspaces`)

| | |
|---|---|
| Description | Maps n8n Agency workspaces to n8n team projects on licensed instances: link or create, members, workflow moves. Shares the `/api/workspaces` prefix with `workspaces`; its routes are under `/{workspace_id}/projects` |
| Auth | Viewer reads, operator writes |
| Storage | The project link per (workspace, instance) is `projects_json` on the `workspaces` row (`workspace_records.set_project`) |
| Key files | `router.py`; guide `docs/workspace-projects.md` |

### n8n_identity (`/api/n8n/identity`)

| | |
|---|---|
| Description | OIDC and SAML login configuration plus MFA enforcement on licensed n8n instances. This configures sign-in to n8n, not to n8n Agency |
| Auth | Viewer reads, admin writes, workspace-scoped. Saving OIDC, SAML or MFA enforcement needs the `sso_ldap` feature switch |
| Storage | None of its own |
| Key files | `router.py`; guide `docs/n8n-identity.md` |

### n8n_credentials (`/api/n8n-credentials`)

| | |
|---|---|
| Description | Mirrors secrets from the n8n Agency store into n8n credentials on an instance through the n8n public API |
| Auth | `require_trusted_request`; viewer for reads; operator of org `default` (`require_install_role`) for `refresh-schemas`, `mirror` and delete |
| Storage | Postgres `credential_mirrors`, one row per instance and secret |
| Key files | `router.py`, `mappings.py`, `known_types.py` |

---

## Runtimes

### docker_mgr (`/api/containers`)

| | |
|---|---|
| Description | Docker containers and multi-container bundles on the local daemon and registered remote hosts (TCP with client TLS or an SSH tunnel): list, inspect, start, stop, restart, logs, deploy from templates with SSE progress, recreate, sandbox and SearXNG probes. Needs `/var/run/docker.sock` for the local host, which is an opt-in compose overlay since 2026-11-24; without it the routes answer 503 or `reachable: false` |
| Auth | `require_trusted_request` and the `select_host` dependency on the whole router. `require_role("operator")` on host registry writes, host test and the two probes |
| Storage | Postgres `docker_hosts`, `data/template_state/<template>/<instance>.json`, `data/ssh_known_hosts`, community templates in `data/templates/*.json`. Bundle secrets are minted into the secrets store |
| Background | `self_network.py` connects the dashboard's own container to bundle networks: `join()` on deploy, `rejoin_all()` at boot. Local host only |
| Key files | `router.py`, `client.py`, `deployer.py`, `bundle.py`, `templates.py`, `template_state.py`, `hosts.py`, `tunnels.py`, `topology_probe.py`, `sandbox_probe.py`, `self_network.py` |

### k8s_mgr (`/api/k8s`)

| | |
|---|---|
| Description | Kubernetes deploy target for n8n: cluster registry, values for the official n8n Helm chart, deploy, release status, rollback, uninstall, adopt and register. Assistant sidecars (sandbox service release, SearXNG manifests). Needs `helm` and `kubectl` in the image |
| Auth | `require_trusted_request` on the whole router. `require_role("operator")` on every mutation |
| Storage | Postgres `k8s_clusters`, `data/k8s/<cluster>/<release>/` (rendered values and the release record). Kubeconfigs and cloud keys only as `$refs` into the secrets store |
| Key files | `router.py`, `clusters.py`, `values.py`, `deployer.py`, `helm.py`, `k8s_secrets.py`, `kubeconfig.py`, `adopt.py`, `sandbox_values.py`, `sandbox_tls.py` |

---

## Agents

### langgraph_agent (`/api/langgraph`)

| | |
|---|---|
| Description | Managed LangGraph agent fleet over the n8n instances. Built-ins per `registry.py`: error-triage, health-reporter, workflow-auditor, remediator, incident-pipeline, autonomous-incident-pipeline. Operator-authored agents are discovered from the workspace vault (`vault_agents.py`). Runs in-process with human-in-the-loop approval, streamed as `langgraph:run` WebSocket events |
| Auth | `require_role("operator")` to register or delete an agent. `require_role("admin")` on `PUT /settings`. Other routes: no role dependency; triage and run reads are workspace-scoped |
| Storage | Postgres `langgraph_runs`. Provider and per-agent model choices in Postgres `app_settings`, key `langgraph`. Reads `errors` for context |
| Background | A run is an `asyncio` task started by an API call |
| Key files | `router.py`, `registry.py`, `runner.py`, `storage.py`, `settings.py`, `tools_local.py`, `tools_mcp.py`, `vault_agents.py`, `agent/` (graph subpackage, no `backend` imports) |

### agents (`/api/agents`)

| | |
|---|---|
| Description | Captures Claude Code sub-agent invocations from hooks (`POST /events`), serves sessions and runs, runs PydanticAI and subprocess agents, the Agent Builder file API, and per-agent resource bindings |
| Auth | `require_trusted_request` on the whole router. The `/{slug}/bindings` routes additionally require a public API key: `require_scope("read")` to read, `require_scope("trigger")` to change |
| Storage | Postgres `agent_runs`. Agent definitions under `data/agents/` (`<slug>.py`, `<slug>.bindings.yaml`, `<slug>.meta.yaml`) |
| Key files | `router.py`, `storage.py`, `builder.py`, `definition.py`, `pydantic_runner.py`, `subprocess_runner.py` |

### assistant (`/api/assistant`, `/api/mcp`)

| | |
|---|---|
| Description | LLM assistant and Code Lab chat with n8n tools, workspace file tools, an MCP client and optional Qdrant RAG. Providers: Anthropic, OpenAI, OpenRouter, Ollama. State-changing tool calls become proposals that an operator confirms or rejects. The package combines two routers: assistant routes and MCP server management (`/api/mcp/servers`, `/api/mcp/tools`) |
| Auth | `require_role("operator")` on chat, tool confirm, tool reject and `POST /jobs`. Other routes, including all of `/api/mcp`: no dependency |
| Storage | Postgres `assistant_settings` and `mcp_servers`; `data/assistant_files/`; `AGENTS.md` at the root of the workspace vault |
| Key files | `router.py`, `mcp_router.py`, `providers.py`, `tools.py`, `workspace_tools.py`, `approvals.py`, `mcp_client.py`, `rag.py`, `completion.py`, `baseline/`, `bindings/` |

### agent_chat (`/api/agent_chat`)

| | |
|---|---|
| Description | Slack invocation surface for the agent fleet over Socket Mode. A no-op unless `SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN` are set. A mention, a direct message or `/agent [agent-id] <request>` runs a fleet agent; without an agent id it is the one in `AGENT_CHAT_DEFAULT_AGENT`, else the fleet default (`error-triage`). Only the Slack user in `AGENT_CHAT_ADMIN_SLACK_ID` may invoke or approve. One HTTP route, `POST /investigate`, hands an alert to the default agent and posts to a Slack channel |
| Auth | `POST /investigate`: its own bearer, `AGENT_CHAT_INVESTIGATE_TOKEN`; 503 when unset. In `local` and `cloud` mode the session middleware also applies, because the prefix is not in the open list |
| Storage | None |
| Key files | `http.py` (router), `app.py`, `approvers.py`, `blocks.py`, `runs.py`. No manifest |

### dashboard_mcp (`/api/mcp-dashboard`)

| | |
|---|---|
| Description | Exposes n8n Agency's own data (workflows, executions, errors, instances, secrets metadata, messages) as a streamable-HTTP MCP server |
| Auth | The MCP endpoint is mounted by `backend/main.py` behind an ASGI gate (`mount_on()`): the `dashboard_mcp` feature switch (404 `feature_disabled` when off), then one of: the `DASHBOARD_MCP_TOKEN` bearer, an operator of org `default` (`install_role`), or `edge` mode with `AGD_REQUIRE_AUTH` off (`mcp_access_status()`). The prefix is exempt from the session login gate; in `local` and `cloud` mode an anonymous caller gets 401 and a viewer 403 |
| Storage | None of its own |
| Key files | `server.py` (the `router` and `mount_on()`) |

### knowledge (`/api/knowledge`)

| | |
|---|---|
| Description | Registry of external knowledge sources that agents can search (only the `qdrant` kind is implemented), connector settings, and the instructions file |
| Auth | No dependency |
| Storage | Postgres `knowledge_sources`; `data/knowledge_instructions.md` |
| Key files | `router.py`, `backends.py`, `storage.py` |

### vault (`/api/vault`)

| | |
|---|---|
| Description | Management routes for the agent-vault sidecar (port 14321): status, bootstrap, mirror a secret into the vault, services, credentials, audit |
| Auth | No dependency |
| Storage | `data/.vault_admin_token`, `data/.vault_admin_creds`, `data/vault-ca.pem` |
| Key files | `router.py`, `client.py`, `service_map.py` |

### second_brain (`/api/second-brain`)

| | |
|---|---|
| Description | Search across local notes, the Qdrant collections in `SB_COLLECTIONS` (off until configured), and rows from `errors` and `messages`. No view since 2026-11-24; the dashboard MCP tool `search_context` calls it |
| Auth | No dependency |
| Storage | No table of its own. Reads `errors`, `messages`, `agent_runs`; Qdrant through `qdrant.py` |
| Key files | `router.py`, `qdrant.py` |

### execution_contracts

| | |
|---|---|
| Description | Shared library for per-run execution contracts, budget enforcement and completion evaluation |
| Auth | No router |
| Storage | `data/agent-runs/<date>/<run_id>/` (run artifacts, `artifacts.py`) |
| Key files | `contracts.py`, `enforcement.py`, `evaluator.py`, `artifacts.py`. No manifest |

---

## Platform

### features (`/api/features`)

| | |
|---|---|
| Description | Feature switches and profiles. `GET` returns the catalog, the profiles and the resolved state; `PUT` sets a profile or overrides; `PUT /{feature_id}` toggles one feature |
| Auth | Viewer reads, admin writes, audited |
| Storage | Postgres `feature_flags` (a `profile` row, one row per override) |
| Key files | `router.py`. The catalog, profiles and the HTTP gate are `backend/features.py`; spec `docs/specs/2026-09-28-feature-profiles.md` |

### admin (`/api/admin`)

| | |
|---|---|
| Description | Secrets store (simple and compound), secret scopes, Infisical browse and write, env view, public API keys for org `default`, setup-complete flag, and the legacy dashboard users list |
| Auth | `trusted` on the whole router. In `local` and `cloud` mode a role tier applies on top (`_tier` in `router.py`, `require_install_role` in `backend/roles.py`): the Secrets view reads (`GET /secrets*`, `/secret-templates`, `/infisical/status`, `/infisical/folders`, `/infisical/secrets`) and `POST /assistant/test` need operator; every other route needs admin. A session counts only when its org is `default`, so a cloud tenant reaches none of them. The admin bearer is admin. Edge mode is unchanged. |
| Storage | Postgres `secret_store`, `secret_scopes`, `app_settings`, `api_keys`. The `/users` routes still read and write `data/users.json`; accounts used for sign-in are in Postgres and managed through `/api/auth` and `/api/orgs` |
| Key files | `router.py`, `infisical_client.py`, `secret_templates.py` |

### public_api (`/api/v1`)

| | |
|---|---|
| Description | Versioned REST surface for external integrations: status, instances, workflows, executions, errors, workflow trigger, error and message webhooks, an HA summary, agent runs. Own OpenAPI docs at `/api/v1/docs` |
| Auth | `X-API-Key` checked against the `api_keys` table (`verify_api_key`, `require_scope`). `trigger` keys satisfy `read` routes |
| Storage | Postgres `api_keys` through `backend/auth/api_keys.py`. `api_keys.py` in this module is the old `data/api_keys.json` store; only the boot-time import in `backend/auth/bootstrap.py` reads it |
| Key files | `router.py`, `auth.py`, `summary.py`, `api_keys.py` |

### notifications (`/api/notifications`)

| | |
|---|---|
| Description | Slack and Discord sinks with event-class routing and coalescing. The sinks are also used by `alerts`. Four routes are seeded with no channel (`errors.n8n_workflow`, `errors.p0`, `incident.escalation`, `backup.failure`), plus `llm_cost.alert` from migration 010. A route sends nothing until it has a channel: `PATCH /api/notifications/config/{event_class}` with `{"slack_channel": "#channel"}` |
| Auth | No dependency |
| Storage | Postgres `notification_routes` |
| Key files | `router.py`, `dispatch.py`, `sinks/` |

### messages (`/api/messages`)

| | |
|---|---|
| Description | Generic notification webhook for n8n workflows. Messages are stored and broadcast as `message` on the WebSocket |
| Auth | `POST /webhook`: `webhook_guard`. List and delete: no dependency |
| Storage | Postgres `messages` (`org_id` added in migration 019) |
| Key files | `router.py`, `collector.py` |

### modules (`/api/modules`)

| | |
|---|---|
| Description | Lists registered modules and their nav entries, reads and sets the isolation mode, lists bundled modules, and runs the community module install flow (discover, inspect, install, uninstall) with an AST capability scan and operator consent. Also pins the HTTP endpoints a module may call. A second router serves community frontend assets at `/modules/{id}/static/...` |
| Auth | `require_role("viewer")` on the whole API router. `require_role("operator")` on isolation change, discover, inspect, install, endpoint changes and uninstall. The static router has no dependency |
| Storage | Postgres `module_installs` (migration 006); `module_endpoints` (026); `data/modules/`, `data/modules-lock.json` |
| Key files | `router.py`, `installer.py`, `scanner.py`, `static_router.py`; runtime in `backend/modules/_runtime/` |

### notes (`/api/notes`)

| | |
|---|---|
| Description | The Harness: an Obsidian-compatible markdown vault that agents and the assistant read and write, with full-text search, tags and backlinks |
| Auth | Viewer on every route; write, append, archive and reindex need operator. The prefix belongs to the `harness` feature switch |
| Storage | Files under `data/workspace/` (moved from `data/notes/`). Postgres index: `notes_fts`, `notes_meta`, `note_links` (migration 003). `skills/` is seeded once from `backend/skills_seed/` unless `AGD_SEED_SKILLS=false` |
| Key files | `router.py`, `storage.py`, `parser.py`, `index.py`, `skills_seed.py` |

### themes (`/api/themes`)

| | |
|---|---|
| Description | The four built-in dashboard themes (`n8n-dark`, `n8n-light`, `default-dark`, `default-light`) and the active theme |
| Auth | No dependency |
| Storage | `frontend/themes/*.json` (the four built-ins). The active id is the `theme` row of Postgres `app_settings`; a retired or unknown stored id resolves to a built-in (`config.resolve_theme_id`). Custom themes are not supported: `data/themes/` is not read and there is no route that saves a theme |
| Key files | `router.py` |

### telemetry (`/api/telemetry`)

| | |
|---|---|
| Description | Local event counters (MCP tool calls, note activity, terminal session starts). On by default; the setting `telemetry_enabled: false` (Postgres `app_settings`) turns it off. Data stays in the install |
| Auth | No dependency |
| Storage | Postgres `telemetry_events`, created by `recorder.py` on first use, not by a migration |
| Key files | `router.py`, `recorder.py` |

