Last updated: 2026-11-24

# Features and profiles

Feature switches decide which surfaces an installation shows and serves. A profile picks a starting set; per-feature overrides adjust it. A switched-off feature leaves the sidebar, its Settings tabs and its Overview widgets, and its API answers 404.

## Turning features on and off

Settings, Features. Everyone with viewer access can read the page; only an admin can change it. The switches are install-wide, so in local and cloud mode that means an admin of the install's own organization: another org's owner gets 403.

1. Pick a profile. With no profile chosen, everything is on.
2. Flip single features under Operate, Build and Admin. A flip that differs from the profile is stored as an override and shows **overridden · reset**. Flipping back to the profile's value removes the override.
3. Changing profile with overrides present asks whether to drop them. Kept overrides still apply on top of the new profile.

Changes apply to the sidebar at once, with no restart.

## Profiles

| Profile | Id | Optional features on |
|---|---|---|
| Agency | `agency` | Promote, Templates, Observe, Reliability, Workers, Alerts, Insights, Consumption meter, LLM Cost, Import and export |
| MSP / hosting partner | `msp` | The Agency set plus Activity and Containers and clusters |
| Enterprise platform team | `enterprise` | All |
| Builder | `builder` | Code Lab, Agents, Harness, AI assistant, Import and export |
| Everything | `everything` | All |

`enterprise` and `everything` switch on the same set today. `everything` is the default when no profile is stored.

Every profile also keeps the four route-guarded switches on: Log streaming, External secrets, Dashboard MCP server and n8n sign-in settings. They go off only by an override.

## Features

Core features are always on and cannot be overridden: Overview, Workflows, Executions / Errors, Instances, Secrets, Admin and settings.

| Feature | Id | Group | What it hides when off | API prefix gated |
|---|---|---|---|---|
| Promote | `promote` | Operate | Promote view | `/api/promote` |
| Templates (requires `promote`) | `templates` | Operate | Templates view, the template pills in Workflows, the Overview drift tile, the drift check | `/api/templates` |
| Observe | `observe` | Operate | Observe view | `/api/otel` (ingest at `/api/otel/v1` stays open) |
| Reliability | `reliability` | Operate | Reliability view | `/api/reliability` |
| Workers | `queues` | Operate | Workers view, Workers widget | `/api/queues` |
| Alerts | `alerts` | Operate | Settings tabs Alerts and Error handler | `/api/alerts` |
| Activity | `activity` | Operate | Activity view | none |
| Insights | `insights` | Operate | Insights view | `/api/insights` |
| Consumption meter | `consumption` | Operate | nothing of its own | `/api/insights/consumption` |
| LLM Cost | `llm_cost` | Operate | LLM Cost view | `/api/llm-cost` (ingest at `/api/llm-cost/ingest` stays open) |
| Log streaming | `log_streaming` | Operate | nothing | none. Route guard: `PUT /api/n8n/events/instances/{id}/source` refuses a move to `push` |
| External secrets | `external_secrets` | Operate | nothing | none. Route guard: `POST /api/n8n/secret-providers/instances/{id}` (new connection) |
| Containers and clusters | `containers` | Operate | Containers view, Settings tab Targets | `/api/containers`, `/api/k8s` |
| Agents | `agents` | Build | Agents view, agent widget | `/api/langgraph` |
| Code Lab | `codelab` | Build | Code Lab view | none |
| Harness | `harness` | Build | Harness and notes views | `/api/notes` |
| AI assistant | `assistant` | Build | Assistant view, Settings tabs Assistant and MCP, assistant widget | none |
| Dashboard MCP server | `dashboard_mcp` | Build | nothing | none. Mount guard: the MCP endpoint at `/api/mcp-dashboard/` (`/_meta/ping` stays open) |
| Import and export | `backup` | Admin | Import and Backup views | none |
| n8n sign-in settings | `sso_ldap` | Admin | nothing | none. Route guard: `PUT /api/n8n/identity/instances/{id}/oidc`, `/saml` and `/mfa` |

## How the state resolves

1. Start from the profile's set (`everything` when none is stored).
2. Apply overrides.
3. Add the core features.
4. Remove any feature whose requirement is off. Two requirements today: Consumption meter needs Insights, and Templates needs Promote (template rollouts write through the promotion ledger). The page shows `needs insights` or `needs promote` on the row.

## What "off" means

- The gate is a middleware on `/api/*`. A request under a disabled feature's prefix answers `404 {"detail": "feature_disabled", "feature": "<id>"}`. The longest matching prefix decides, so `/api/insights/consumption` belongs to Consumption meter, not Insights.
- Ingest paths stay open while a feature is off: the OTLP receiver and the LLM Cost device push. Data keeps arriving; only the views and read APIs go away.
- Features with no API prefix in the table (Activity, Code Lab, AI assistant, Import and export) are hidden in the UI only. Their endpoints still answer.
- The four route-guarded switches close single calls, not a prefix, and hide nothing in the UI. The guarded route answers `404 {"detail": "feature_disabled"}` (`features.require()`); the MCP mount answers the same body as the middleware. Reads on those modules still answer. Log streaming off stops new moves to push: an instance already on push keeps its ingest and can be moved back to poll. External secrets off stops new connections: test, reload and delete still answer.
- Background loops that check their switch and skip while off: the Reliability scan, alert delivery, the LLM Cost poller, the consumption check. Other collectors were not seen to check it.
- A surface with no catalog entry is always on.

## API

| Call | Role | Does |
|---|---|---|
| `GET /api/features` | viewer | Current profile, all profiles with their sets, every feature with `enabled` and `override`. |
| `PUT /api/features` | admin | Body `profile`, `overrides` (`{id: true, false or null}`; `null` clears one), `reset_overrides`. At least one of `profile` or `overrides` is required. |
| `PUT /api/features/{id}` | admin | Body `enabled`: `true`, `false`, or `null` to clear the override. |

Unknown profile, unknown feature, or switching off a core feature answers 400. Both writes are recorded in the audit log (`features.update`, `features.toggle`).

## Storage and settings

State lives in the Postgres table `feature_flags` (since 2026-11-24): one `profile` row and one `overrides.<feature id>` row per override, so two people changing different switches both keep their change. A change takes effect on the next request on the replica that made it, and on other replicas within `AGD_STATE_SYNC_SEC` seconds (default 2). There are no env vars for feature switches.

The `feature_overrides` key of the removed licence module is no longer read. On the first boot of a release with the four route-guarded switches, a `feature_overrides.<id> = false` for `dashboard_mcp`, `log_streaming`, `external_secrets` or `sso_ldap` becomes an override that switches that feature off (`features.carry_legacy_overrides()`, marker `_migrations.feature_overrides_carried_v1` in `app_settings`). It runs once, so switching the feature back on in Settings holds. Other names under `feature_overrides` (`notes`, `workflow_promotion`) are not carried: switch Harness or Promote off here.

## Limits and what is not built

- One state per installation. There is no per-org, per-workspace or per-user feature set.
- Switches are not access control. They hide surfaces and close API prefixes for everyone, admins included.
- Profiles are fixed in `backend/features.py`. Custom profiles cannot be defined from the UI or the API.
- A profile question in the setup wizard. A fresh install is on Everything until an admin picks a profile here.
