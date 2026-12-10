# Port manifest

Lineage of code vendored from AgeniusDesk CE (`Mfrostbutter/ageniusdesk-ce`). One line per file: the CE commit it came from, and whether it was copied verbatim or adapted (with the reason). To pull a CE release forward, run `git diff <sha>..<new> -- <path>` in the CE checkout for each line and apply what matters. Spec: `docs/specs/2026-09-06-ce-module-runtime-harness-codelab-port.md` section 8.

License: CE is MIT (`NOTICES-ageniusdesk-ce.txt`); this repo is Sustainable Use License.

## 2026-09-06, CE 0.6.0, commit `c9e8f191a3750b797ebfcd5b618f3df5f19d228d`

Module system, isolation runtime, and host bridge (spec phases 1 and 2).

| Path | Status | Notes |
|---|---|---|
| `backend/module_registry.py` | verbatim | Replaces the older v2 registry (`Archive/2026-09-06-pre-ce-module-port/` on the branch `archive/pre-cleanup-2026-11-24`). |
| `backend/modules/__init__.py` | verbatim | Registration with `_isolation_mode()` and `start_isolated_workers()`. |
| `backend/modules/modules/__init__.py` | verbatim | |
| `backend/modules/modules/installer.py` | verbatim | Audit row goes to Postgres `module_installs` (migration 006) through the db shim. |
| `backend/modules/modules/router.py` | verbatim | `require_role` / `current_user` resolve through the roles shim in `backend/auth_gate.py`. |
| `backend/modules/modules/scanner.py` | verbatim | |
| `backend/modules/modules/static_router.py` | verbatim | |
| `backend/modules/modules/manifest.json` | verbatim | |
| `backend/modules/_runtime/__init__.py` | verbatim | |
| `backend/modules/_runtime/bridge.py` | verbatim | notes.* maps onto v2 `notes/storage.py` and `notes/index.py` (same function names; index is Postgres). |
| `backend/modules/_runtime/containers.py` | verbatim | |
| `backend/modules/_runtime/contrib.py` | verbatim | |
| `backend/modules/_runtime/endpoints.py` | verbatim | |
| `backend/modules/_runtime/http_bridge.py` | verbatim | |
| `backend/modules/_runtime/identity.py` | verbatim | `login_enforced()` mirrors `AGD_REQUIRE_AUTH`; gate off resolves to operator, not CE's synthetic admin. |
| `backend/modules/_runtime/proxy.py` | verbatim | |
| `backend/modules/_runtime/supervisor.py` | verbatim | |
| `agd_module_worker/__init__.py` | verbatim | |
| `agd_module_worker/main.py` | verbatim | |
| `agd_module_worker/sandbox.py` | verbatim | |
| `backend/audit.py` | verbatim | |
| `backend/net.py` | verbatim | `AGD_EGRESS_ALLOW_CIDRS` added to `backend/config.py`. `assert_safe_probe_url` is not yet wired into v2's n8n or knowledge clients. |
| `backend/modules/assistant/completion.py` | adapted | v2 `providers.py` has no job config, OpenAI-compatible provider table, or custom base URL; the key resolves from the saved config then the conventional `$PROVIDER_KEY`. Referer header points at this repo. |
| `frontend/js/community-modules.js` | verbatim | Replaces the in-page loader; `installHostContext()` and `window.AgeniusDesk` on the host page are gone (the iframe bridge provides it). |
| `frontend/js/views/settings-modules.js` | verbatim | |
| `frontend/js/lib/html.js` | verbatim | |
| `backend/modules/docker_mgr/manifest.json` | adapted | v2 manifest plus CE's `capabilities` block. |
| `backend/modules/assistant/manifest.json` | adapted | v2 manifest plus CE's `capabilities` block (host list trimmed to the providers v2 supports). |
| `tests/test_module_security.py` | adapted | Async client, Postgres audit rows, edge-header owner over the roles shim, no CSRF. |
| `tests/test_docker_capability_scanner.py` | verbatim | |
| `tests/test_module_runtime.py` | adapted | ASGI `AsyncClient` in place of `TestClient`. |
| `tests/test_module_worker.py` | verbatim | |
| `tests/test_host_bridge.py` | adapted | Async bridge client on the test loop (the notes index is a Postgres pool bound to it); the end-to-end worker test serves the bridge with `server.serve()` on the same loop. |
| `tests/test_http_bridge.py` | adapted | Async bridge client. |
| `tests/test_worker_identity.py` | adapted | Gate enforced per test; the open-install case expects operator. |
| `tests/test_fleet_contrib.py` | adapted | Async client, line wraps. |
| `tests/test_proxmox_bridge_contract.py` | verbatim | Skips unless the community modules checkout sits beside this repo. |
| `backend/modules/assistant/workspace_tools.py` | adapted | Four description strings wrapped for the 120-column lint; logic verbatim. |
| `backend/modules/notes/skills_seed.py` | verbatim | |
| `backend/skills_seed/` (all files) | verbatim | czlonkowski/n8n-skills (MIT) as vendored by CE, with `LICENSE-n8n-skills.txt`, `NOTICES-n8n-skills.txt`, `NOTICES-APACHE-2.0.txt`, and CE's router `README.md`. |
| `tests/test_skills_seed.py` | verbatim | |
| `backend/modules/notes/storage.py` | adapted | Took CE's README seed (reworded for this product), append lock, pristine-README refresh, and layout comment; kept this repo's `migrate_legacy_vault()` and the Postgres index (CE's SQLite `INDEX_DB` wiring not taken). Prior-seed hash is this repo's own 2026-08 seed. |
| `backend/modules/assistant/baseline/loader.py`, `seed.py` | adapted | CE's AGENTS.md-at-workspace-root, legacy migration, and pristine refresh; the prior body hash is this repo's own seed; seed wording mentions Knowledge > Instructions. |
| `frontend/js/views/notes.js` | adapted | Only CE's `__harnessOpenPath` deep-link taken (navigates to `notes`, not `knowledge`); this repo's view otherwise unchanged, title Workspace. |
| `tests/test_modules_rbac.py` | adapted | Finding C3 of CE `tests/test_cross_module_review.py`; the rest of that file covers CE-only modules. |
| `backend/modules/assistant/approvals.py` | verbatim | |
| `frontend/js/components/tool-approval.js` | verbatim | |
| `tests/js/tool_approval_check.mjs`, `tests/test_tool_approval_frontend.py` | verbatim | Skips without `node`. |
| `frontend/js/views/codelab.js` | adapted | CE's file replaces this repo's (which was a strict subset). Fleet endpoints renamed to `/api/langgraph/...`, the register dialog navigates to `langgraph`, and a Run action for PydanticAI agents (SSE from `/api/agents/builder/run`) was added from the archived Agent Lab. Pre-port copy in `Archive/2026-09-07-agent-lab/` on the branch `archive/pre-cleanup-2026-11-24`. |
| `backend/modules/langgraph_agent/vault_agents.py` | adapted | CE `agent_fleet/vault_agents.py`: badge `workspace` instead of `vault`, `source="workspace"` on the AgentDef, module-name prefix and log prefixes renamed. |
| `backend/modules/assistant/mcp_client.py` | adapted in part | CE's read/write classification block (`CONFIRM_*`, `detect_profile`, `server_confirm_policy`, `classify_read_only`) and the descriptor `tool_map` shape; the rest of the file is this repo's. |
| `backend/modules/assistant/providers.py` | adapted in part | CE's `_dispatch_tool`, per-job block (`JOB_SURFACES`, `build_jobs`, `get_job_config`, `provider_key_status`), `default_codelab_instructions`, and the `instructions` parameter on `chat()`; the Agent Lab persona path was removed. |
| `backend/modules/assistant/router.py` | adapted in part | CE's `/jobs`, `/tools/confirm`, `/tools/reject`, job resolution in `/chat`, and the `jobs`/`key_status`/`instruction_defaults` config fields, on this repo's router. |
| `backend/modules/langgraph_agent/router.py`, `registry.py`, `tools_local.py`, `runner.py` | adapted in part | CE `agent_fleet`: register/delete/tools/status routes (delete archives instead of removing), `framework`/`source` fields and the workspace merge in the registry, `TOOL_REGISTRY`/`resolve_tools`/`tool_catalog` (no `tools_mcp`), and the `_run_pydantic` adapter. |
| `tests/test_assistant_tool_gate.py` | adapted | Async client and the roles shim (`auth_gate.current_user` monkeypatched; anonymous under the gate is 401, not 403); `workspace_write` and tool-map descriptor cases added. |

Host-side changes made for the port (not vendored): `backend/auth_gate.py` (`current_user`, `login_enforced`, `require_role`, `role_at_least` over `backend/roles.py`), `backend/config.py` (`agd_egress_allow_cidrs`), `backend/main.py` (bridge and worker lifecycle, `community_module_identity` middleware), `backend/migrations/006_module_installs.sql`, `Dockerfile` (`COPY agd_module_worker/`), `frontend/js/themes.js` (`agd:theme-changed`), `frontend/js/app.js`, `tests/conftest.py` (`isolate_module_paths`).

## 2026-09-06, community modules, commit `476b0e2c060b2ef5f6d64138e1a38d1438b0b844`

Source: `Mfrostbutter/ageniusdesk-community-modules` (MIT, same author). The bundled tier (spec section 4.2) and the Proxmox adoption (4.3).

| Path | Status | Notes |
|---|---|---|
| `modules/proxmox/` (all files) | verbatim | Community `modules/proxmox/` subtree, `__pycache__` dropped. Replaces the built-in (`Archive/2026-09-06-builtin-proxmox/` on the branch `archive/pre-cleanup-2026-11-24`). Its `manifest.json` still names the community repo as `repo`/`homepage`. |
| `modules/_template/_host.py` | adapted | Copy of `modules/proxmox/_host.py` with `MODULE_ID` and the Proxmox wording changed. |
| `modules/README.md` | adapted | From community `CONTRIBUTING.md` and `README.md`: bundled install paths, no `backend.*` imports (isolation), `host.http`, route policy, scanner table. |
| `modules/AI-SETUP-PROMPT.md` | adapted | From community `AI-SETUP-PROMPT.md` for the bundled tier. |
| `tests/test_proxmox_bridge_contract.py` | adapted | Default module dir is now the bundled tree, so it runs in CI. |
| `modules/proxmox/manifest.json` | adapted | `min_app_version` lowered from 0.6.0 to 0.1.0: this product's `APP_VERSION` is still 0.1.0 and the manifest gate compares against it. Community GitHub installs that require 0.2.0 or later stay blocked until the version question is settled. |
| `modules/youtube-research/` | adapted | Community `modules/youtube-research/` subtree, `__pycache__` dropped. `manifest.json`: version 0.3.0, `min_app_version` 0.1.0, `repo`/`homepage` point here, `host.http` endpoints `whisper` and `captions` with `timeout_s`. `_host.py`: `http_request`/`http_grant` added (from the proxmox facade). New `engines.py` (whisper sidecar, captions sidecar, inline captions, fallback order). `router.py`: engine selection, `/config` reports granted engines. `store.py`: legacy import reads the Postgres `research_jobs` table through `backend.db` and drops `artifact_dir`. `static/`: engine switch and in-fragment folder picker replace the datalist. `tests/test_engines.py` and `tests/conftest.py` added; `README.md` rewritten. 2026-11-24, version 0.3.1: `llm.py` builds its request per model family (no `temperature` and an effort for Claude 5, the Responses API for current OpenAI models on a direct key), from its own short table checked against the host's by `tests/test_llm_rule_drift.py`; `X-Title` and two messages say n8n Agency; `tests/test_llm_rules.py` added. |

Host-side changes for phase 6 (not vendored): `backend/config.py` (`agd_agents_enabled`, `agents_enabled()`, `agd_assistant_autorun`, `agd_assistant_confirm_mcp`), `backend/main.py` (`agents_enabled` on `/api/status`), `backend/modules/assistant/tools.py` (`STATE_CHANGING_TOOLS`, audit summary), `frontend/js/app.js` (`window.__agentsEnabled`, Agent Lab view and nav sub-group removed), `frontend/index.html`, `frontend/js/views/assistant.js` (pending cards), `settings.js` (per-surface Instructions card over `/api/assistant/jobs`), `langgraph.js` (`workspace` badge, Archive button), `tests/test_vault_agents.py`. `frontend/js/views/agent-builder.js` moved to `Archive/2026-09-07-agent-lab/` (on the branch `archive/pre-cleanup-2026-11-24`).

Host-side changes for phase 5 (not vendored): `backend/modules/assistant/tools.py` (workspace tools appended to `TOOL_DEFINITIONS`, dispatched, writes audited), `backend/main.py` (`ensure_skills` after `ensure_baseline`), `backend/modules/langgraph_agent/tools_local.py` (`workspace_*` `@tool` wrappers, `fleet_tools`), `registry.py` (`AgentDef.workspace_write`), `backend/modules/notes/manifest.json` (nav label Harness), `frontend/js/views/knowledge.js`, `langgraph.js`, `settings.js`, tests `test_workspace_tools.py`, `test_constitution_file.py`, `test_fleet_workspace_tools.py`.

Host-side changes for phase 4 (not vendored): `backend/module_registry.py` (`HttpEndpointDecl.timeout_s`, clamped 1..1800), `backend/modules/_runtime/endpoints.py` (revision carries `timeout_s`), `backend/modules/_runtime/http_bridge.py` (client timeout per endpoint), `frontend/js/lib/markdown.js` (`renderMd` moved out of the archived `views/research.js`; `errors.js` and `langgraph.js` import it from there), `docker-compose.yml` and `.env.example` (research bind mount and `RESEARCH_*` removed), `pyproject.toml` (`yt-dlp`), `tests/test_youtube_research_module.py`. The built-in `backend/modules/research/` and `views/research.js` sit in `Archive/2026-09-06-builtin-research/` on the branch `archive/pre-cleanup-2026-11-24`; the `research_jobs` table stays for the module's one-time import.

Host-side changes for the tier (not vendored): `backend/modules/modules/installer.py` (`source="local"`, `list_bundled`, `auto_install_bundled`, `_promote`, post-install hooks, `_migrate_legacy_proxmox`), `router.py` (`GET /api/modules/bundled`, `source` on inspect and install), `backend/modules/__init__.py` (`_auto_install_bundled`), `settings-modules.js` (bundled group), `backend/config.py` (`agd_bundled_auto_install`), `Dockerfile` (`COPY modules/`), CI (second pytest run over `modules/`).

## 2026-09-25, CE commit `cfafe5deca87c4ce2913604580f65dcf84d7dea6` (Observe)

Embedded OpenTelemetry receiver, trace waterfall, per-node AI cost, silent-failure detection, dead-man's switch, trace backfill, instance attribution. Newest CE commit touching observability: `8fc033d`. Core feature here, not an optional module.

| Path | Status | Notes |
|---|---|---|
| `backend/modules/observability/__init__.py` | verbatim | |
| `backend/modules/observability/manifest.json` | adapted | Name Observe, `frontend.nav` block added. |
| `backend/modules/observability/router.py` | adapted | Ingest auth moved from CE's `main.py` middleware into the `_ingest_guard` route dependency (404 off, 401 token, 429 per-IP+token bucket, 413 body cap). Query routes carry `require_trusted_request` + `require_role` (viewer reads, operator mutations) and the workspace scope (`current_workspace`/`scope_filter`); `instance_id=all` means the workspace. OTLP/JSON hex trace/span ids are converted before protobuf parsing (CE base64-decoded them). Pricing routes use `backend/pricing.py`. |
| `backend/modules/observability/storage.py` | adapted | Postgres: batch insert via `unnest(...)` with `ON CONFLICT (trace_id, span_id) DO NOTHING RETURNING id` (the shim's `executemany` cannot bind named params), positional `set_costs`/`set_health`, `agd_now(?)` for `datetime('now', ?)`, id-threshold prune instead of `NOT IN`, `attributes_json::jsonb ->>` for `json_extract`. List/metrics/count take an instance list for workspace scope. |
| `backend/modules/observability/instance_map.py` | adapted | `agd_now()` in the pin upsert. |
| `backend/modules/observability/ingest.py` | adapted | Non-finite floats stored as strings (the column is read back as jsonb). |
| `backend/modules/observability/cost.py` | adapted | Imports the shared `backend.pricing`; CE `observability/pricing.py` not vendored. |
| `backend/modules/observability/health.py` | verbatim | |
| `backend/modules/observability/backfill.py` | verbatim | Docstring wording only. |
| `backend/modules/observability/export.py` | new | OTLP export endpoint from `AGD_PUBLIC_URL` for Docker (loopback to host.docker.internal) and Kubernetes (loopback skipped). Replaces CE `docker_mgr/templates._otel_export_env`. |
| `backend/modules/n8n_proxy/coverage.py` | verbatim | |
| `backend/modules/n8n_proxy/client.py` | adapted in part | `dockerize_url`, `get_execution_raw`, `get_execution_raw_for`, `get_execution_raw_by_instance`. |
| `backend/modules/n8n_proxy/router.py` | adapted in part | `/executions` folds `silent`; best-effort (a store error never fails the list). |
| `backend/modules/errors/collector.py` | adapted in part | `store_error` honors a caller `occurred_at`; the broadcast carries the stored value. |
| `backend/modules/insights/aggregator.py` | adapted in part | `summary.silent_failures`. |
| `backend/ratelimit.py` | adapted | `TokenBucket` verbatim; `client_ip` uses the socket peer only (v2 has no `AGD_TRUST_FORWARDED_FOR`). |
| `frontend/js/views/observability.js` | adapted | Setup state uses this repo's env names and deploy paths; workspace-aware scope; CE tour hooks dropped. |
| `frontend/js/components/trace-waterfall.js` | adapted | `openTraceModal` passes `instance_id` to `/by-execution`. |
| `frontend/js/views/errors.js`, `workflows.js`, `insights.js`, `dashboard.js`, `components/workflow-detail-panel.js`, `css/components.css` | adapted in part | Trace/Observe buttons, silent pills and timeline blocks, Silent failures tile. CE `components/error-item.js` not vendored (errors render inline here). |
| `frontend/index.html`, `frontend/js/app.js` | adapted in part | Observe nav entry, view registration, global `otel:silent` toast. |
| `docs/architecture/silent-failure-detection.md`, `docs/architecture/instance-attribution.md`, `docs/media/silent-failures/*.png` | adapted | Port note; attribution backfill section rewritten for this repo. |
| `docs/specs/2026-06-26-opentelemetry-observability.md`, `2026-06-27-cost-observability.md`, `2026-07-07-silent-failure-detection.md`, `2026-08-14-trace-backfill-from-execution-history.md` | verbatim + note | Port note at the top lists the differences (Postgres, auth, workspace scope). |
| `tests/test_otel_receiver.py`, `test_health_detection.py`, `test_health_deadman.py`, `test_instance_map.py`, `test_trace_backfill.py`, `test_trace_backfill_paths.py`, `test_backfill_api.py` | adapted | Async client on Postgres; CE session/CSRF auth replaced by `AGD_REQUIRE_AUTH` + admin token / `current_user` monkeypatch; the aiosqlite migration test replaced by a migration 009 column check. Receiver file adds auth-bypass, body cap, rate limit, workspace scope, hex-id JSON, and `/executions` silent cases. |
| `tests/fixtures/execution_25173_raw.json`, `tests/fixtures/trace_25173_real_spans.json` | verbatim | |
| `tests/test_otel_export.py` | new | Docker/Kubernetes export env, collector `occurred_at`, insights `silent_failures`. Covers what CE `test_n8n_bundle.py` tested for OTEL. |

Host-side changes (not vendored): `backend/migrations/009_otel.sql` + `009_rollback.sql` (all CE columns folded into one CREATE, BIGINT ns, DOUBLE PRECISION, `agd_now()`), `backend/config.py` (`agd_otel_ingest_rate`, `agd_otel_max_body_bytes`), `backend/main.py` (startup warning when enabled without a token), `backend/n8n_topology.py` (`EnvContext.otel_*`, `otel_env`, appended in `env_for` for main/worker/webhook), `backend/modules/docker_mgr/templates.py` (bundle ctx gets the export target), `backend/modules/k8s_mgr/values.py` (`ReleaseSpec.otel_*`, `config.extraEnv`, header from Secret `<release>-otel`), `k8s_secrets.py` (that Secret), `deployer.py` (`_otel_fields`), `pyproject.toml` (`opentelemetry-proto`), `.env.example`, `deploy/enterprise-stack*/` (collector exports to AGD's own receiver with `AGD_OTEL_TOKEN` and stamps `agd.instance.name`).

## 2026-09-27, CE commit `cfafe5deca87c4ce2913604580f65dcf84d7dea6` (Backups)

| Path | Status | Notes |
|---|---|---|
| `backend/scheduler.py` | verbatim | |
| `backend/modules/backups/__init__.py`, `remote.py` | verbatim | |
| `backend/modules/backups/manifest.json` | adapted | `license` dropped, description mentions the offsite copy. |
| `backend/modules/backups/service.py` | adapted | `list_backups(scope)` filters to the workspace's instance ids. |
| `backend/modules/backups/router.py` | adapted | `register_job()` (idempotent; the routes register the job when the lifespan has not), workspace-scoped list, `agd.audit` lines on settings save, run and delete. |
| `backend/modules/n8n_proxy/client.py` | adapted in part | `export_all_workflows_for` (per-instance, cursor-paginated). |
| `frontend/js/views/backup.js` | verbatim | Replaces the pre-backups export view. |
| `docs/backups.md` | adapted | From CE `docs/guide/import-export.md` (scheduled and offsite sections) plus an Enterprise differences section. |
| `tests/test_backups.py` | adapted | Async client; CE session/CSRF auth replaced by `AGD_REQUIRE_AUTH`; `BACKUPS_DIR` isolated per test; workspace-scope and delete cases added. |

Host-side changes (not vendored): `backend/main.py` (register the job, start and stop the scheduler), `pyproject.toml` (`s3` extra, `minio` in `dev`), `Dockerfile` (image installs `s3`), `docs/backup-restore.md`, `docs/modules.md`.

## 2026-09-27, CE commit `cfafe5deca87c4ce2913604580f65dcf84d7dea6` (Fleet Health, error-handler install, instance rename and key rotation, webhook guard)

| Path | Status | Notes |
|---|---|---|
| `backend/modules/n8n_proxy/client.py` | adapted in part | `_instance_health`, `fleet_health` (takes a workspace `scope`). |
| `backend/modules/n8n_proxy/router.py` | adapted in part | `GET /fleet/health` (workspace-scoped), `PATCH /instances/{id}` rename and `POST /instances/{id}/rotate-key` (operator, audited; no per-instance TLS arg, v2's `test_connection_with` has none), error-handler auto-install on create. |
| `backend/modules/errors/router.py` | adapted in part | Handler template, status and one-click install, `install_handler_into`, `handler_dashboard_url`. Template and status carry `require_trusted_request`; install is operator and audited. |
| `backend/n8n_workflows/global-error-handler.json` | verbatim | Handler v2: BUG-014 fix (top-level `workflow`), `x-agd-webhook-token` header. |
| `backend/webhook_guard.py` | adapted | CE `main.py` `_legacy_webhook_ok` + `_ingest_rate_ok` as a route dependency on both webhooks. |
| `frontend/js/views/fleet-health.js` | adapted | Errors tab renders its own compact rows (CE `components/error-item.js` depends on globals v2 registers only inside the Errors view); standard section header. |
| `frontend/js/views/settings.js` | adapted in part | Rename and Rotate on the instance row, Error Handler tab with status, one-click install and a blob download of the template. |
| `tests/test_fleet_health.py`, `test_coverage_warning.py`, `test_error_handler_install.py`, `test_error_handler_contract.py`, `tests/fixtures/error_trigger_payload.json` | verbatim | `test_fleet_health.py` adds scope and route cases; `test_error_handler_install.py` line-wrapped for ruff. |
| `tests/test_instance_rename_rotate.py` | adapted | Async client, `AGD_REQUIRE_AUTH` instead of CE roles. |

Host-side changes (not vendored): `backend/config.py` (`agd_webhook_token`, `agd_ingest_rate`), `backend/main.py` (startup warning without a webhook token), `backend/modules/messages/router.py` (guard), `backend/modules/langgraph_agent/router.py` (HITL `by` set from the server-derived approver, the v2 equivalent of CE `353cd47`, which took `by` from the client), `frontend/index.html` + `app.js` (Fleet Health nav), `.env.example`, `tests/test_webhook_guard.py`, `tests/test_langgraph_resume_identity.py`.

## 2026-09-27, CE commit `cfafe5deca87c4ce2913604580f65dcf84d7dea6` (dashboard cards, error lookback, public agent runs, MCP fleet tools, MCP gate)

| Path | Status | Notes |
|---|---|---|
| `backend/module_registry.py` | adapted in part | `DashboardCardDecl`, `ContributesDecl.dashboard_cards` (CE `cd13d7d`). |
| `backend/modules/_runtime/http_bridge.py` | adapted in part | `build_url` repeats list/tuple query values (CE `cd13d7d`). |
| `frontend/js/views/dashboard.js` | adapted in part | `loadModuleWidgets`, `moduleCardHtml`, `mountModuleCard`; lookback select on Recent Errors, window label on Failure Rate (v2 keeps its execution-sample failure rate; CE switched it to Insights). |
| `frontend/js/error-prefs.js` | verbatim | |
| `frontend/js/views/errors.js`, `settings.js` | adapted in part | Range select reads and writes the shared lookback (was a per-tab sessionStorage key with three options); Settings > Error Handler gains the window card. |
| `backend/modules/errors/collector.py` | adapted in part | `90d` range; `all` or empty counts every error in `get_error_count_range`. |
| `backend/modules/langgraph_agent/runner.py` | adapted in part | `claim`, `RunStartError`, `start` from CE `agent_fleet/runner.py` (`b762317` + the single-flight race fix); `resume` releases a stale claim; MCP prefetch before build. |
| `backend/modules/langgraph_agent/tools_mcp.py` | adapted | From CE `agent_fleet/tools_mcp.py`. Binds only tools `classify_read_only` marks read-only; disabled servers skipped. |
| `backend/modules/langgraph_agent/tools_local.py`, `router.py` | adapted in part | `resolve_tools` resolves `mcp__` names; `/tools` lists cached MCP tools; `/triage` starts through `runner.start`. |
| `backend/modules/public_api/router.py` | adapted in part | `GET /agents`, `POST /agents/{id}/runs` (audited), `GET /agents/runs/{id}` over `langgraph_agent`. |
| `backend/modules/assistant/mcp_client.py` | adapted in part | `_normalize_tool` carries `_mcp_annotations`, so server readOnly/destructive hints reach `classify_read_only`. |
| `backend/modules/dashboard_mcp/server.py` | adapted in part | CE `main.py` MCP gate (`_dashboard_mcp_token_ok` + operator fallback) as `mcp_access_status` inside the mount's ASGI gate. |

Host-side changes (not vendored): `modules/README.md` (host contributions), `docs/api-reference.md`, `docs/security.md`, tests `test_module_dashboard_cards.py`, `test_error_lookback.py`, `test_public_api_agents.py`, `test_langgraph_mcp_tools.py`, `test_dashboard_mcp_gate.py`; `test_langgraph_triage.py` resets the single-flight slot its stubbed run never releases.

## 2026-09-27, CE commit `cfafe5deca87c4ce2913604580f65dcf84d7dea6` (onboarding, ticket sink)

| Path | Status | Notes |
|---|---|---|
| `frontend/js/components/coachmarks.js`, `getstarted.js`, `connect-n8n-guide.js`, `error-handler-prompt.js` | verbatim | |
| `frontend/js/onboarding/index.js`, `journey.js` | verbatim | v2 has no `/api/auth/me`, so the two-factor milestone stays hidden. |
| `frontend/js/onboarding/tours.js` | adapted | Re-anchored to v2: instances, AI settings and MCP are Settings tabs (their steps moved under `settings`); tours added for promote, fleet, observe, llm-cost and the Agents hub; account step dropped. |
| `frontend/css/components.css` | adapted in part | Get-started card, connect guide and coachmark blocks appended. |
| `frontend/js/app.js`, `wizard.js`, `views/dashboard.js`, `views/settings.js` | adapted in part | `agd:view-rendered` + tour hook, `__priorView`, first-visit marker; wizard done step opens the connect guide or the error-handler prompt; `#getstarted-slot`; Help & Tips tab. |
| `backend/modules/ticket_sink/__init__.py`, `manifest.json` | verbatim | |
| `backend/modules/ticket_sink/mcp_client.py` | adapted | TLS flag from `backend.net.tls_verify`. |
| `backend/modules/ticket_sink/service.py` | adapted | `list_mappings(scope)` filters to the workspace's instance ids. |
| `backend/modules/ticket_sink/router.py` | adapted | Viewer role and workspace scope on reads; test-fire audited. |
| `backend/migrations/011_ticket_sink.sql` | adapted | CE `database.py` `_migrate` table as a Postgres migration (`agd_now()` defaults). |
| `backend/modules/errors/collector.py` | adapted in part | Fire-and-forget sink dispatch, task refs held in `_sink_tasks`. |
| `tests/test_ticket_sink.py` | adapted | Async client, no CE session auth; workspace-scope, disabled test-fire and collector dispatch cases added. |

Host-side changes (not vendored): `.env.example`, `docs/modules.md`.
