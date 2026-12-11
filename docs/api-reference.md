Last updated: 2026-11-22

# API reference

HTTP API of n8n Agency by module. Curated: every module is listed, and each section says when internal routes are left out. The machine-readable spec is `/openapi.json` on a running instance; the public v1 API has its own at `/api/v1/openapi.json`.

## Conventions

- Base URL: `https://<dashboard-host>`.
- Content type: `application/json` unless noted.
- Errors: `{"detail": ...}` with the status code. `detail` is a string or an object.
- Workspace scope: routes marked "scoped" read `?workspace=<id>`, then the `X-AGD-Workspace` header, then `all`. An unknown workspace, or one outside the caller's org or membership, is a 400 (`backend/workspaces.py`).
- Instance paths: an `{instance_id}` path parameter outside the session's org is a 404 on every route (app-level dependency `instance_path_guard`).

## Auth

### Modes

`AGD_AUTH_MODE` selects the mode (`backend/auth/mode.py`). Unset or unknown runs as `edge`.

| Mode | Identity |
|---|---|
| `edge` | Edge headers (`Cf-Access-Authenticated-User-Email`, `X-Forwarded-User`) or the `AGD_ADMIN_TOKEN` bearer. No accounts |
| `local` | Accounts in PostgreSQL, password login, org SSO, MFA. No signup |
| `cloud` | `local` plus signup, Google, Microsoft and GitHub sign-in, several orgs per user, plans |

### Middleware (`backend/auth/middleware.py`)

Applies to every request, before any route dependency.

| Rule | Behavior |
|---|---|
| Login gate | `local` and `cloud`: an `/api/*` request needs a session cookie, the admin bearer, or a module-runtime self-call. Otherwise 401 `login_required` |
| Open prefixes | Exempt from the login gate (they authenticate on their own): `/api/auth/`, `/api/v1/`, `/api/mcp-dashboard`, `/api/otel/v1`, `/api/llm-cost/ingest`, `/api/errors/webhook`, `/api/messages/webhook`, `/api/n8n/events/ingest/` |
| CSRF | A request with a session and an unsafe method must send an `Origin` (or `Referer`) matching `AGD_PUBLIC_URL`, the CORS extras, or the request host (`X-Forwarded-Host` only with `AGD_TRUST_FORWARDED_FOR=true`). Otherwise 403 `csrf_origin_mismatch`. Exempt: `/api/auth/saml/*/acs` and `/slo` |
| MFA policy | Org has `mfa_required` and the session does not satisfy it: 403 `mfa_enrollment_required` on everything except `/api/auth/` |
| Session cookie | `__Host-agd_session` when `AGD_PUBLIC_URL` is https, else `agd_session` |

Feature gate (`backend/features.py`): a switched-off feature answers 404 `{"detail": "feature_disabled", "feature": "<id>"}` on its API prefix. Four switches guard single routes instead and answer 404 `{"detail": "feature_disabled"}` there: `log_streaming` (move an instance to push), `external_secrets` (new secret-provider connection), `sso_ldap` (n8n OIDC, SAML and MFA writes), `dashboard_mcp` (the MCP endpoint).

| Feature | Prefix | Stays open when off |
|---|---|---|
| `promote` | `/api/promote` | |
| `templates` (requires `promote`) | `/api/templates` | |
| `observe` | `/api/otel` | `/api/otel/v1` |
| `reliability` | `/api/reliability` | |
| `queues` | `/api/queues` | |
| `alerts` | `/api/alerts` | |
| `insights` | `/api/insights` | |
| `consumption` (requires `insights`) | `/api/insights/consumption` | |
| `llm_cost` | `/api/llm-cost` | `/api/llm-cost/ingest` |
| `containers` | `/api/containers`, `/api/k8s` | |
| `agents` | `/api/langgraph` | |
| `harness` | `/api/notes` | |

### Tiers used in the tables below

| Tier | Dependency | Meaning |
|---|---|---|
| open | none, path on the open list | No check |
| session | none | `local`/`cloud`: any live session or the admin bearer (middleware). `edge`: no check in the app. On a POST, PUT, PATCH or DELETE the default for writes applies on top: operator, unless the route is on the opt-out list (below) |
| trusted | `require_trusted_request` | `local`/`cloud`: session or admin bearer. `edge`: no-op unless `AGD_REQUIRE_AUTH=true`, then an edge header or the admin bearer |
| viewer, operator, admin | `require_role(...)`, usually with `trusted` | Role at or above the named one. 401 when anonymous, 403 below |
| org owner, org admin | `caller()` in `backend/auth/orgs_router.py` | Org role on the session's active org |
| fresh | `fresh_or_403` or `_need_fresh` | Session re-authenticated within 15 minutes, else 403 `step_up_required`. Service principals (admin bearer, edge) pass |
| key:read, key:trigger | `require_scope(...)` | `X-API-Key` with that scope |
| ingest token | `webhook_guard`, `_ingest_guard` | See Ingest tokens |

Role resolution (`backend/roles.py`, `backend/auth/access.py`):

| Caller | Role |
|---|---|
| Admin bearer (`AGD_ADMIN_TOKEN`), any mode | admin |
| Session, org role `owner` or `admin` | admin |
| Session, org role `member` | The membership's role for the requested workspace, else its `*` entry. Under `all`: the lowest role across entries |
| Session with no membership, or a `member` with no role for the requested workspace | none (401) |
| `edge`: identity listed in `AGD_EDGE_ADMINS` | admin |
| `edge`: any other edge identity | operator |
| `edge`: no identity, `AGD_REQUIRE_AUTH` off (needs `AGD_ALLOW_OPEN_EDGE=true` to start) | operator |

### Default for writes (`backend/write_gate.py`)

Every POST, PUT, PATCH and DELETE under `/api/` needs the operator role or higher, whatever the route declares. The check is an app-level dependency, so a route added later has it without asking. It runs before the route's own dependencies, which can only ask for more: a viewer gets `403 Requires the operator role`, a caller with no role gets `401`.

The routes it does not apply to are listed in `WRITE_OPT_OUT` in that file, one line each with the reason:

| Group | Routes | What decides instead |
|---|---|---|
| Ingest | `POST /api/errors/webhook`, `/api/messages/webhook`, `/api/otel/v1/traces`, `/api/llm-cost/ingest`, `/api/n8n/events/ingest/{instance_id}` | The ingest token |
| Sign-in and recovery | `POST /api/auth/setup`, `signup`, `signup/complete`, `signup/resend`, `lookup`, `login`, `mfa/verify`, `password/forgot`, `password/reset`, `invites/preview`, `invites/accept`, `saml/{org}/acs`, `saml/{org}/slo` | No session exists yet; the mailed token, the invite token or the IdP signature |
| The caller's own account | `POST /api/auth/logout`, `reauth`, `org`, `password/change`, `verify/send`, `email/change`, `email/remove-alias`, `mfa/enroll`, `mfa/confirm`, `mfa/disable`, `mfa/recovery/regenerate`, `PATCH /api/auth/me`, `DELETE /api/auth/sessions/{prefix}`, `DELETE /api/auth/identities/{provider}` | Any signed-in user, on their own account |
| Org membership | `POST /api/orgs`, `POST /api/orgs/{org}/leave` | Any signed-in user. Every other `/api/orgs` write needs org owner or admin, who hold the admin role and pass the default |
| Agent bindings | `POST /api/agents/{slug}/bindings`, `.../{category}`, `.../resolve`, `DELETE .../{category}/{alias}` | An installation API key with the `admin` scope |
| The caller's own view | `POST /api/n8n/instances/{instance_id}/activate`, `POST /api/insights/refresh`, `POST /api/telemetry/terminal/session` | Any role; nothing shared changes |

Two sub-apps are mounted under `/api/` and are outside the default, each with its own check: `/api/v1` (API key and scopes on every route) and `/api/mcp-dashboard` (its token or an installation administrator).

Community-module routes (`/api/<module-id>/...`) have the same floor. The module middleware resolves the caller's role on the installation and refuses a write below operator; the default then reads that role, not the session's workspace role.

### Ingest tokens (`backend/auth/ingest_tokens.py`)

Used by `/api/errors/webhook`, `/api/messages/webhook` (kind `webhook`) and `/api/otel/v1/traces` (kind `otel`).

| Item | Value |
|---|---|
| Header | `x-agd-webhook-token` or `x-agd-otel-token`, else `Authorization: Bearer` |
| Per-org token | Prefix `agdi_`. Minted at `POST /api/orgs/{org}/ingest-tokens`. Stored as SHA-256. Stamps its org on what the call stores |
| Install-wide token | `AGD_WEBHOOK_TOKEN` or `AGD_OTEL_TOKEN`. Means org `default` |
| No install token set | A call without a per-org token is refused (401). With `AGD_OPEN_INGEST=true`: open, org `default`, except in `cloud` mode |

## Public API v1

Separate ASGI sub-app mounted at `/api/v1` (`backend/main.py`). Docs at `/api/v1/docs`.

Auth: `X-API-Key` header, checked against the `api_keys` table (`backend/modules/public_api/auth.py`, `backend/auth/api_keys.py`). Keys are `agd_<token>`, stored as SHA-256, shown once. Disabled and expired keys are refused; `last_used_at` is updated on use.

| Scope | Satisfies |
|---|---|
| `read` | `read` |
| `trigger` | `read`, `trigger` |
| `write:instances` | `read`, `write:instances` |
| `write:secrets` | `read`, `write:secrets` |
| `admin` | all |

No route requires `write:instances`, `write:secrets` or `admin` today.

Create keys at `POST /api/orgs/{org}/api-keys` (scopes list, optional `workspace_id`) or `POST /api/admin/api-keys` (single scope, org `default`).

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/v1/status` | key:read | System status and version |
| `GET` | `/api/v1/n8n/instances` | key:read | Configured n8n instances, no API keys |
| `GET` | `/api/v1/n8n/workflows` | key:read | Workflows on the active instance |
| `GET` | `/api/v1/n8n/workflows/{workflow_id}` | key:read | One workflow |
| `POST` | `/api/v1/n8n/workflows/{workflow_id}/trigger` | key:trigger | Trigger a workflow |
| `GET` | `/api/v1/n8n/executions` | key:read | Recent executions |
| `GET` | `/api/v1/n8n/executions/{execution_id}` | key:read | One execution |
| `GET` | `/api/v1/errors` | key:read | Recent workflow errors, paginated |
| `POST` | `/api/v1/errors/webhook` | any valid key | Receive an error from an n8n error handler workflow |
| `POST` | `/api/v1/messages/webhook` | any valid key | Receive a message |
| `GET` | `/api/v1/ha/summary` | key:read | Aggregated status for the Home Assistant coordinator |
| `GET` | `/api/v1/agents` | key:read | Catalog of fleet agents |
| `POST` | `/api/v1/agents/{agent_id}/runs` | key:trigger | Start a fleet agent run. 409 while another run is live. A HITL agent parks for approval in the UI |
| `GET` | `/api/v1/agents/runs/{run_id}` | key:read | Run record: status, event log, result |

## Sign-in and account (`/api/auth`)

`backend/auth/router.py`. The prefix is on the open list; each handler checks for itself. Routes that need a session answer 409 `auth_mode_edge` in `edge` mode. Omitted: none.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/auth/state` | open | `{mode, needs_setup, authenticated, user, email_provider, open_edge, install_admin}`; `cloud` adds `signup`, `social`; an open install (edge mode, gate off) adds `admin_token_configured`. `open_edge`, `install_admin` and `admin_token_configured` are booleans and are also in the `auth` block of `/api/status` |
| `POST` | `/api/auth/setup` | open | `local` only, while no identity exists. Body `{email, password, display_name?, org_name?}`. Creates the first owner. 409 `setup_done`, `use_signup` (cloud), `auth_mode_edge` |
| `POST` | `/api/auth/signup` | open | `cloud` only (409 `signup_disabled` otherwise). Body `{email, password, display_name?}`. 202. Creates a pending user and sends a verification link |
| `POST` | `/api/auth/signup/resend` | open | `cloud` only. Body `{email}`. 202 |
| `POST` | `/api/auth/lookup` | open | Body `{email}`. Routing for the login page: password, or SSO when the domain's org requires it. `edge` returns `{method: "edge"}` |
| `POST` | `/api/auth/login` | open | Body `{email, password}`. Sets the session cookie, or returns `{ok: false, mfa_required: true, challenge}`. 401 `invalid_credentials`, 403 `verify_email`, `no_membership`, `sso_required`, 429 `too_many_attempts` |
| `POST` | `/api/auth/mfa/verify` | open | Body `{challenge, code}`. Second step of a password login: TOTP or recovery code |
| `POST` | `/api/auth/logout` | open | Revoke the session and clear the cookie. `redirect` carries the IdP end-session URL when RP logout is on |
| `POST` | `/api/auth/reauth` | session | Body `{password, code?}`. Step-up: restarts the fresh window |
| `GET` | `/api/auth/me` | session | The signed-in user |
| `PATCH` | `/api/auth/me` | session | Body `{display_name}` |
| `POST` | `/api/auth/org` | session | Body `{org_id}`. Switch the session's active org. Refused when the target requires its own SSO |
| `GET` | `/api/auth/sessions` | session | The user's sessions |
| `DELETE` | `/api/auth/sessions/{session_prefix}` | session | Revoke one session |
| `POST` | `/api/auth/mfa/enroll` | session, fresh | New pending TOTP secret (QR and text). Not active until confirmed |
| `POST` | `/api/auth/mfa/confirm` | session, fresh | Body `{code}`. Turns MFA on, issues recovery codes, signs out other sessions |
| `POST` | `/api/auth/mfa/disable` | session, fresh | Body `{code}` (TOTP or recovery code) |
| `POST` | `/api/auth/mfa/recovery/regenerate` | session, fresh | Body `{code}`. New recovery codes |
| `DELETE` | `/api/auth/identities/{provider}` | session, fresh | Unlink a social or SSO identity. 409 `last_identity` |
| `POST` | `/api/auth/password/change` | session, fresh | Body `{current_password, new_password}` |
| `POST` | `/api/auth/password/forgot` | open | Body `{email}`. Always 202 |
| `POST` | `/api/auth/password/reset` | open | Body `{token, new_password}` |
| `POST` | `/api/auth/verify/send` | session | 202. Send a verification link |
| `GET` | `/api/auth/verify` | open | Link target. Redirects to `/login` |
| `POST` | `/api/auth/email/change` | session, fresh | Body `{new_email}`. 202. Verify link to the new address (1 h), cancel link to the old (24 h) |
| `GET` | `/api/auth/email/confirm`, `/api/auth/email/cancel` | open | Link targets. Redirect to `/login` |
| `POST` | `/api/auth/email/remove-alias` | session, fresh | Body `{email}` |
| `GET` | `/api/auth/invites/{token}` | open | Invite preview |
| `POST` | `/api/auth/invites/accept` | open | Body `{token, password?, display_name?}`. Existing account: needs a session with that address. New: creates the account |

### SSO and social

Browser redirect flows. All open; the state cookie, the IdP signature or the session carries the proof.

| Verb | Path | Summary |
|---|---|---|
| `GET` | `/api/auth/oidc/{org}/start`, `/api/auth/oidc/{org}/callback` | Org OIDC (`backend/auth/oidc_router.py`). Purposes: `login`, `test`, `stepup`. Google and Microsoft sign-in reuse these paths with the provider slug in place of `{org}` |
| `GET` | `/api/auth/saml/{org}/metadata` | SP metadata for the IdP admin |
| `GET` | `/api/auth/saml/{org}/start` | Start SAML login |
| `POST` | `/api/auth/saml/{org}/acs` | Assertion consumer service, HTTP-POST binding. CSRF-exempt |
| `GET` | `/api/auth/saml/{org}/finish` | Completes a test or step-up begun at the ACS |
| `GET`, `POST` | `/api/auth/saml/{org}/slo` | Single logout. CSRF-exempt |
| `GET` | `/api/auth/oauth/github/start`, `/api/auth/oauth/github/callback` | GitHub sign-in (`backend/auth/social_router.py`). Purposes: `login`, `link`, `stepup` |

Page routes in `backend/main.py`: `/login`, `/invite/{token}`, `/login/sso/{org}` (straight to the org's IdP).

## Organizations (`/api/orgs`)

`backend/auth/orgs_router.py`. The caller is resolved on `{org}`: a session must have that org active (404 `org_not_found` otherwise). The admin bearer and `edge` identities apply to org `default` only: admin bearer and listed edge admins are owner, other edge identities are member, and `edge` with `AGD_REQUIRE_AUTH` off is owner. Omitted: none.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `POST` | `/api/orgs` | session, verified email | `cloud` only (409 `single_org_mode`). Body `{name}`. New org, caller is owner, session moves to it |
| `GET` | `/api/orgs/{org}` | member | Org record with entitlements |
| `PATCH` | `/api/orgs/{org}` | org admin for `name`; org owner + fresh for the rest | Body: `name`, `sso_mode` (`off`, `optional`, `required`), `sso_breakglass_owners`, `mfa_required`, `session_idle_sec`, `session_max_sec`, `default_workspace_roles`, `confirm`. 409 `sso_prerequisites`, `confirm_required`, `enroll_first` |
| `POST` | `/api/orgs/{org}/leave` | member (session) | End the caller's membership. 409 `last_owner` |
| `GET` | `/api/orgs/{org}/domains` | org admin | Claimed domains |
| `POST` | `/api/orgs/{org}/domains` | org admin | Body `{domain}`. Returns the TXT record to publish |
| `POST` | `/api/orgs/{org}/domains/{domain}/verify` | org admin | Check the TXT record |
| `DELETE` | `/api/orgs/{org}/domains/{domain}` | org admin | 409 `last_verified_domain` |
| `GET` | `/api/orgs/{org}/idp` | org admin | The org's IdP |
| `PUT` | `/api/orgs/{org}/idp` | org admin, fresh | Create or replace the IdP (one per org), `kind` `oidc` or `saml`. A raw `client_secret` is promoted to the secret store. Endpoint changes void the last test |
| `DELETE` | `/api/orgs/{org}/idp` | org owner, fresh | 409 `sso_mode_active` |
| `POST` | `/api/orgs/{org}/idp/test` | org admin (session) | Start a test round trip in a popup |
| `GET` | `/api/orgs/{org}/sso/pending` | org admin | Users the IdP asserted who have no membership |
| `DELETE` | `/api/orgs/{org}/sso/pending/{email}` | org admin | Dismiss one |
| `GET` | `/api/orgs/{org}/members` | org admin | Members |
| `PATCH` | `/api/orgs/{org}/members/{user_id}` | org admin; org owner to change `org_role` | Body `{org_role?, workspace_roles?}`. 409 `managed_by_idp`, `last_owner` |
| `POST` | `/api/orgs/{org}/members/{user_id}/mfa/reset` | org owner, fresh | Clear a member's second factor. The member is emailed and signed out |
| `DELETE` | `/api/orgs/{org}/members/{user_id}` | org admin; org owner to remove an owner | 409 `last_owner`, `use_leave` |
| `POST` | `/api/orgs/{org}/members/{user_id}/sessions/revoke` | org admin | Sign a member out |
| `GET` | `/api/orgs/{org}/invites` | org admin | Open invites |
| `POST` | `/api/orgs/{org}/invites` | org admin | Body `{email, org_role?, workspace_roles?}`. Returns the link; `emailed` says whether it was sent. 409 `already_member` |
| `DELETE` | `/api/orgs/{org}/invites/{invite_id}` | org admin | Revoke |
| `GET` | `/api/orgs/{org}/api-keys` | org admin | Live keys, metadata only |
| `POST` | `/api/orgs/{org}/api-keys` | org admin, fresh | Body `{name, scopes?, scope?, workspace_id?}`. Returns `key` once |
| `DELETE` | `/api/orgs/{org}/api-keys/{key_id}` | org admin | Disable |
| `GET` | `/api/orgs/{org}/ingest-tokens` | org admin | Tokens (metadata) and the header per kind |
| `POST` | `/api/orgs/{org}/ingest-tokens` | org admin, fresh | Body `{name, kind}`, `kind` is `webhook` or `otel`. Returns `token` once and its `header` |
| `DELETE` | `/api/orgs/{org}/ingest-tokens/{token_id}` | org admin | Disable |

"org admin" means org role `owner` or `admin`.

## Status, health, WebSocket (`backend/main.py`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/status` | session, scoped | `configured`, `active_instance`, `theme`, `version`, `websocket_clients`, `agents_enabled`, `features`, `health_endpoints`, `workspace`, `auth`, `active_instance_in_scope` |
| `GET` | `/api/health/docker-env` | session | `{in_docker}` |
| `GET` | `/readyz` | open | `{status, failed, critical, subsystems}`. `status` is `ok`, `degraded` (an optional subsystem failed at startup), `starting` or `not_ready`. `200` for `ok` and `degraded`, else `503`. Pings the database |
| `WS` | `/ws` | session cookie in `local`/`cloud` (close code 4401 without one); open in `edge` | Server messages are `{"event": ..., "data": ...}`. An event carrying `org_id` goes only to that org's connections. Events include `n8n_event`, `backfill_progress`, `backfill_done` |

## Features (`/api/features`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/features` | viewer | Profile, profiles and the feature catalog with resolved state |
| `PUT` | `/api/features` | admin | Body `{profile?, overrides?, reset_overrides?}`. Profiles: `agency`, `msp`, `enterprise`, `builder`, `everything`. Core features cannot be switched off (400). Audited |
| `PUT` | `/api/features/{feature_id}` | admin | Body `{enabled}`; `null` clears the override. Audited |

## Errors (`/api/errors`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `POST` | `/api/errors/webhook` | ingest token (`webhook`) | Body fields, all optional: `workflow_id`, `workflow_name`, `execution_id`, `node_name`, `error_message`, `error_type`. Stored under the token's org. Returns `{success, error_id}`. 401 bad token, 429 over `AGD_INGEST_RATE` per minute per IP and token |
| `GET` | `/api/errors` | session, scoped | Query `limit`, `offset`, `workflow_id`, `range` (`24h`, `7d`, `30d`, empty), `instance_id` (`active`, `all`, id). Returns `errors`, `count_24h`, and `count_range` when `range` is set |
| `GET` | `/api/errors/grouped` | session, scoped | Errors grouped by workflow, node and error type |
| `POST` | `/api/errors/clear-group` | session | Body `{workflow_id, node_name?, error_type?, purge_n8n?}`. Delete a group's rows on the active instance |
| `DELETE` | `/api/errors/{execution_id}` | session | Delete one row; `purge_n8n` (default true) also deletes the execution in n8n |
| `POST` | `/api/errors/sync` | session | Query `limit`. Backfill from n8n's failed executions |
| `DELETE` | `/api/errors` | session | Query `before_date`, `workflow_id`, `purge_n8n`, `instance_id`. Clear errors |
| `GET` | `/api/errors/handler-template` | trusted | Global error handler workflow JSON; `dashboard_url` pre-fills the URL |
| `GET` | `/api/errors/handler-status` | trusted | `{configured, installed, active, workflow_id, name}` for the active instance |
| `POST` | `/api/errors/install-handler` | operator | Body `{dashboard_url?, activate?}`. Import or reuse the handler on the active instance. Audited |

## Messages (`/api/messages`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `POST` | `/api/messages/webhook` | ingest token (`webhook`) | Body `{title?, body?, level?, source?}`, `level` is `info`, `success`, `warning` or `error`. Stored under the token's org and broadcast. Returns `{success, message_id}` |
| `GET` | `/api/messages` | session | Query `limit`, `offset`. The session org's messages |
| `DELETE` | `/api/messages/{message_id}` | operator | Delete one |
| `DELETE` | `/api/messages` | operator | Query `before_date`. Clear |

## Ticket sink (`/api/ticket-sink`)

Off unless `AGD_TICKET_SINK_ENABLED`.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/ticket-sink/status` | viewer, scoped | `enabled`, `mcp_url_set`, `client_id_set`, `reply_interval_min`, `groups_tracked` |
| `GET` | `/api/ticket-sink/mappings` | viewer, scoped | Query `limit`. Error group to ticket mappings |
| `POST` | `/api/ticket-sink/test-fire` | operator | Run a synthetic error through the sink. Creates a real PSA ticket. 409 when disabled or unconfigured, 502 when the sink fails. Audited |

## n8n instances and proxy (`/api/n8n`)

Router-level `trusted` (`backend/modules/n8n_proxy/router.py`). Routes marked operator add `require_role("operator")`. Omitted: `POST /api/n8n/setup` (legacy first-run), `POST /api/n8n/test-creds` (setup wizard), `POST`/`DELETE /api/n8n/workflows/{id}/inject-trigger`.

`color` on an instance or a workspace is a plain CSS colour (`backend/colors.py`): empty, `#` plus 3, 4, 6 or 8 hex digits, a colour name (letters only, at most 24), or `rgb()`, `rgba()`, `hsl()` or `hsla()` with numeric arguments. Any other value is refused with 422. A stored value that does not pass reads as an empty string.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/n8n/instances` | trusted, scoped | Instances in the caller's workspace. `active_id` is the caller's own; `default_id` is the installation default, empty when the caller cannot see that instance |
| `POST` | `/api/n8n/instances` | trusted, scoped | Body `{name, url, api_key, color?, owner_email?, owner_password?, login_url?, runtime?, topology?, deploy_ref?}`. Lands in the scope's workspace, or the org's first workspace under `all` |
| `PUT` | `/api/n8n/instances/{instance_id}` | trusted | Update an instance |
| `PATCH` | `/api/n8n/instances/{instance_id}` | operator | Body `{name}`. Rename only |
| `DELETE` | `/api/n8n/instances/{instance_id}` | trusted | Remove an instance |
| `POST` | `/api/n8n/instances/{instance_id}/activate` | trusted | Set the active instance. With a session: for that browser session, as the cookie `agd_instance`. Without one (`edge` mode, admin bearer): for the whole install, operator, audited. See `architecture.md`, "Workspace and active instance in the browser" |
| `POST` | `/api/n8n/instances/{instance_id}/default` | installation administrator | Make the instance the installation default: what API keys, the dashboard MCP token and error webhooks that name no instance use. No session's own selection changes. Audited as `instance.default_set` |
| `POST` | `/api/n8n/instances/{instance_id}/rotate-key` | operator | Body `{api_key}`. Swap the stored key after the new key connects |
| `POST` | `/api/n8n/instances/{instance_id}/api-key/mint` | operator, scoped | Body `{label?, expires_days?}`. Mint a scoped n8n key over the owner session and store it as the instance key |
| `GET` | `/api/n8n/instances/{instance_id}/capabilities` | trusted, scoped | Stored capability record; null until probed |
| `POST` | `/api/n8n/instances/{instance_id}/capabilities/refresh` | operator, scoped | Re-probe edition, key scopes and licensed endpoints |
| `PUT` | `/api/n8n/instances/{instance_id}/workspace` | operator | Body `{workspace_id}`. Move an instance into a workspace |
| `GET` | `/api/n8n/instances/{instance_id}/topology` | trusted | Stored topology, or derived from the managed Docker bundle |
| `GET` | `/api/n8n/instances/{instance_id}/health` | trusted | Per-role readiness (main, worker, webhook, runners, postgres, redis, proxy) |
| `POST` | `/api/n8n/instances/{instance_id}/assistant/probe` | operator | Round trip through the instance's AI Assistant sandbox |
| `GET` | `/api/n8n/instances/{instance_id}/login` | trusted | `{url}`: the browser address for "Sign in to n8n" (the login URL, else the URL), with a `$NAME` reference resolved. Scheme, host, port and path only. 404 without a stored owner login, or when the value is not an `http(s)` URL. Never the email or password |
| `GET` | `/api/n8n/fleet/health` | trusted, scoped | Workflow health across the workspace's instances |
| `GET` | `/api/n8n/test` | trusted | Test the active instance's connection |
| `GET` | `/api/n8n/workflows` | trusted | Workflows on the active instance |
| `GET` | `/api/n8n/workflows/{workflow_id}` | trusted | One workflow |
| `POST` | `/api/n8n/workflows/{workflow_id}/trigger` | trusted | Body `{payload?}`. Trigger a workflow |
| `POST` | `/api/n8n/workflows/{workflow_id}/active` | trusted | Body `{active}` |
| `DELETE` | `/api/n8n/workflows/archived` | trusted | Hard-delete every workflow flagged `isArchived` on the active instance |
| `DELETE` | `/api/n8n/workflows/{workflow_id}` | trusted | Hard-delete one workflow |
| `GET` | `/api/n8n/workflows/{workflow_id}/export` | trusted | One workflow as JSON |
| `GET` | `/api/n8n/export/all` | trusted | All workflows as a JSON array |
| `GET` | `/api/n8n/backup` | trusted | Full backup as a JSON file with metadata |
| `POST` | `/api/n8n/import` | trusted | Import a workflow JSON into the active instance |
| `GET` | `/api/n8n/executions` | trusted | Recent executions |
| `GET` | `/api/n8n/executions/{execution_id}` | trusted | One execution |
| `GET` | `/api/n8n/users` | trusted | Users on the active instance |
| `POST` | `/api/n8n/users/invite` | trusted | Body `{email, role?}`; default role `global:member` |
| `DELETE` | `/api/n8n/users/{user_id}` | trusted | Delete a user on the active instance |

## n8n events (`/api/n8n/events`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `POST` | `/api/n8n/events/ingest/{instance_id}` | per-instance bearer (the instance's `events_token`) | n8n log-streaming webhook destination. Body: one event or a list, each `{id, eventName, ts, payload}`. 202 `{accepted, duplicate, rejected}`. 401 bad token, 404 when push is not enabled for the instance. In `local`/`cloud` the login gate applies first: this path is not on the open list |
| `GET` | `/api/n8n/events` | viewer, scoped | Query `instance_id` (`all`, `active`, id), `prefix`, `hours`, `limit`, `workflow_id` |
| `GET` | `/api/n8n/events/summary` | viewer, scoped | Per-instance stats |
| `GET` | `/api/n8n/events/instances/{instance_id}/source` | viewer, scoped | `event_source`, `push_available`, `push_reason`, `destination_id`, `callback_url`, `groups`, `available_groups`, `default_callback_url`, 24 h counts |
| `PUT` | `/api/n8n/events/instances/{instance_id}/source` | operator, scoped | Body `{event_source, callback_url?, groups?}`. `push` registers the n8n destination (409 when log streaming is unavailable); `poll` removes it. Audited |

Failure events also create `errors` rows and feed alert incidents. Every accepted event is broadcast as `n8n_event`.

## n8n identity (`/api/n8n/identity`)

SSO and MFA settings on a connected n8n instance. Not the n8n Agency sign-in.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/n8n/identity/instances/{instance_id}` | viewer, scoped | SSO state, OIDC and SAML config without secrets, MFA state, and the URLs an IdP needs |
| `PUT` | `/api/n8n/identity/instances/{instance_id}/oidc` | admin, scoped | Save the OIDC config. n8n validates the discovery endpoint. A `$NAME` as `clientSecret` needs an installation administrator |
| `PUT` | `/api/n8n/identity/instances/{instance_id}/saml` | admin, scoped | Save the SAML config from a metadata URL or XML, then set the login toggle |
| `POST` | `/api/n8n/identity/instances/{instance_id}/saml/test` | admin, scoped | n8n's SAML test; returns the IdP redirect |
| `PUT` | `/api/n8n/identity/instances/{instance_id}/mfa` | admin, scoped | Body `{enforced}` |

## n8n secret providers (`/api/n8n/secret-providers`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/n8n/secret-providers/instances/{instance_id}` | viewer, scoped | Provider types and connections. Settings are never returned |
| `POST` | `/api/n8n/secret-providers/instances/{instance_id}` | operator, scoped | Body `{name, type, settings, is_global?, project_ids?}`. Create a connection, then test and reload it. A `$NAME` setting value needs an installation administrator |
| `POST` | `/api/n8n/secret-providers/instances/{instance_id}/{name}/test` | operator, scoped | Test a connection |
| `POST` | `/api/n8n/secret-providers/instances/{instance_id}/{name}/reload` | operator, scoped | Reload a connection |
| `DELETE` | `/api/n8n/secret-providers/instances/{instance_id}/{name}` | operator, scoped | Delete a connection |

## n8n credentials mirror (`/api/n8n-credentials`)

Pushes secrets into n8n as credentials. Reads need viewer. Writes need operator, and in `local` and `cloud` mode a session in org `default`: the secret store and the Infisical identity are install-wide.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/n8n-credentials/{instance_id}/mappings` | viewer | Credential types the instance supports, with live schemas (cached 5 minutes) |
| `POST` | `/api/n8n-credentials/{instance_id}/refresh-schemas` | operator | Drop the schema cache for the instance |
| `POST` | `/api/n8n-credentials/{instance_id}/mirror` | operator | Body `{items: [{secret_name, credential_type, skip?, source?, env?, path?}]}`. `source` is `local` (the encrypted store, default) or `infisical` (the value is read from the connected Infisical project at push time and not stored; `env` and `path` select where). A prior mirrored credential is deleted before the new one is created. Returns one result per item; one failure does not abort the batch. The per-secret instance scope applies to `local` only. An item fails with `Infisical not configured` when no Infisical project is connected |
| `GET` | `/api/n8n-credentials/{instance_id}/mapped` | viewer | Mirror state. Infisical entries are keyed `infisical:<name>` |
| `DELETE` | `/api/n8n-credentials/{instance_id}/{secret_name}` | operator | Delete the mirrored n8n credential (best effort) and forget the mapping |

## Workspaces (`/api/workspaces`)

Workspaces belong to an org and live in the `workspaces` table. In `local` and `cloud` a session resolves only its active org's workspaces; `all` means that org's instances. In `edge` and for the admin bearer `all` is fleet-wide.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/workspaces` | session, scoped | The caller's workspaces with instance counts, plus the current scope |
| `POST` | `/api/workspaces` | operator | Body `{name, color?}`. Id derived from the name (`Acme` gives `ws_acme`). `color` follows the rule under n8n instances |
| `PUT` | `/api/workspaces/{workspace_id}` | operator on that workspace | Rename or recolor, `default` included |
| `DELETE` | `/api/workspaces/{workspace_id}` | operator on that workspace | Archive. Refused for `default`, an org's last workspace, and while it holds instances |

### Workspace projects (`backend/modules/n8n_projects`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/workspaces/{workspace_id}/projects` | viewer | Per instance: mapping state and what the key allows. No n8n calls |
| `GET` | `/api/workspaces/{workspace_id}/projects/{instance_id}` | viewer | Team projects, users, and the mapped project's members and workflows |
| `PUT` | `/api/workspaces/{workspace_id}/projects/{instance_id}` | operator | Body `{project_id}` links a project; `{create: true, name?}` creates one |
| `DELETE` | `/api/workspaces/{workspace_id}/projects/{instance_id}` | operator | Forget the mapping. n8n is untouched |
| `PUT` | `/api/workspaces/{workspace_id}/projects/{instance_id}/members` | operator | Body `{members: [{user_id, role}]}`. Roles `viewer`, `operator`, `admin` map to project viewer, editor, admin |
| `POST` | `/api/workspaces/{workspace_id}/projects/{instance_id}/move` | operator | Body `{workflow_ids}`. Transfer workflows into the mapped project |

## Workers and queues (`/api/queues`)

Queue-mode instances only. Samples come from three paths: n8n metrics, Redis, worker health ports.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/queues/instances` | viewer, scoped | `{instances, tick_sec}`. One card per queue-mode instance: counts, paths, Redis, workers, `workers_ready`, `workers_desired`, thresholds, config, open alerts |
| `GET` | `/api/queues/instances/{instance_id}` | viewer, scoped | One card, or `{queue_mode: false, topology_summary}` |
| `GET` | `/api/queues/instances/{instance_id}/series` | viewer, scoped | Query `hours` (0.05 to 168, default 24), `source`. Returns `{since, points, workers}` |
| `POST` | `/api/queues/instances/{instance_id}/sample` | operator, scoped | Sample now and judge alert conditions. 400 when not in queue mode |
| `PUT` | `/api/queues/instances/{instance_id}/config` | operator, scoped | Body `{metrics_prefix?, bull_prefix?, redis_host?, redis_port?, thresholds?: {backlog_min?, backlog_sustained_sec?, starved_sustained_sec?}}`. Stored under `queue` on the instance record. Thresholds must be positive. The topology's Redis password follows `redis_host` only when an installation administrator saved it. Audited |
| `GET` | `/api/queues/instances/{instance_id}/diagnose` | viewer, scoped | Per path: whether it answers, the error, and the fix. The Redis target is returned without its password |

## Observe (`/api/otel`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `POST` | `/api/otel/v1/traces` | ingest token (`otel`) | OTLP/HTTP traces, protobuf or JSON. 404 unless `AGD_OTEL_ENABLED`. 401 bad token, 429 over `AGD_OTEL_INGEST_RATE`, 413 over `AGD_OTEL_MAX_BODY_BYTES`, 400 unparseable. 200 `{"partialSuccess": {}}`. Spans are stored under the token's org |
| `GET` | `/api/otel/status` | viewer, scoped | Receiver state and span counts. `forward` is the state of forwarding to an external OTLP backend (`AGD_OTEL_FORWARD_URL`): counters for every reader; `endpoint`, `headers`, `config_error` and `last_error` for an installation administrator only in cloud mode |
| `GET` | `/api/otel/traces` | viewer, scoped | Query `limit` (1 to 500), `instance_id` (empty or `active`, `all`, id), `workflow_id`. One trace per execution |
| `GET` | `/api/otel/metrics` | viewer, scoped | Query `window_hours` (1 to 720), `instance_id`, `workflow_id`. The metrics strip: `executions`, `errors`, `error_rate`, `throughput_per_hr`, `avg_ms`, `p50_ms`, `p95_ms`, `silent_failures`, `silent_rate`, `spend_usd`. `sources` says `n8n` or `traces` for each; `traces` is the span-derived set; `n8n.insights` and `n8n.duration` carry `available` and a `reason`. `null` where there is nothing to compute from |
| `GET` | `/api/otel/traces/{trace_id}` | viewer, scoped | All spans of a trace, priced on read |
| `GET` | `/api/otel/by-execution/{execution_id}` | viewer, scoped | Query `instance_id`. Resolve an execution id to its trace |
| `GET` | `/api/otel/pricing` | viewer | Price-book status |
| `POST` | `/api/otel/pricing/refresh` | operator | Refresh the price book from OpenRouter's models API |
| `GET` | `/api/otel/pull/status` | viewer | The scheduled model-usage pull (`AGD_LLM_PULL_INSTANCES`): which instances it reads and each one's last pass. Held in memory |
| `GET` | `/api/otel/backfill/preview` | viewer, scoped | Query `instance_id`, `since`, `until`. Dry-run counts: `completed`, `already_traced`, `backfill_traced`, `outside_retention`, `rebuildable`, `coverage` |
| `POST` | `/api/otel/backfill/run` | operator, scoped | Body `{instance_id?, since?, until?, limit?, detect_health?}`. Rebuild traces from execution history for one instance. One at a time: 409 while another runs. Progress over the WebSocket |

## LLM Cost (`/api/llm-cost`)

Omitted: `GET /api/llm-cost/forwarder/{name}` (forwarder install scripts, tier `session`), `POST /api/llm-cost/mqtt/test` (operator).

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `POST` | `/api/llm-cost/ingest` | device token (`Authorization: Bearer`) | Forwarder push. 401 bad or revoked token, 413 over 256 KB, 422 nothing accepted |
| `GET` | `/api/llm-cost/state` | viewer | Full state |
| `GET` | `/api/llm-cost/card` | viewer | `spendToday`, `spendMtd`, `estimated`, `worstQuota`, `alerts`, `topAlert`, `sources`, `healthy`, `burnPerHour`, `currency` |
| `GET` | `/api/llm-cost/alerts` | viewer | Evaluated alerts |
| `GET` | `/api/llm-cost/events` | viewer | Query `limit`. Health transitions |
| `GET` | `/api/llm-cost/types` | viewer | Source types |
| `GET` | `/api/llm-cost/sources` | viewer | Sources with secret resolution status |
| `POST` | `/api/llm-cost/sources` | operator; installation administrator with a secret option | Body `{type, display_name?, id?, enabled?, interval_sec?, options?}`. Secret options must be `$NAME` references (400 for a raw key), and a reference needs an installation administrator (403). Every type takes the option `instance_id`, which ties the source's billed spend to that n8n instance. Audited |
| `PUT` | `/api/llm-cost/sources/{source_id}` | operator; installation administrator to change the options of a source with a secret option | Body `{display_name?, enabled?, interval_sec?, options?}` |
| `DELETE` | `/api/llm-cost/sources/{source_id}` | operator | Delete a source |
| `POST` | `/api/llm-cost/sources/{source_id}/test` | operator | Test a source |
| `GET` | `/api/llm-cost/sources/{source_id}/detail` | viewer | Snapshot with detail; `detailStale` when served from the last good one |
| `POST` | `/api/llm-cost/refresh` | operator | Body `{source_id?}`. Request a poll |
| `GET` | `/api/llm-cost/history` | viewer | Query `source_id`, `scope` or `window` (one required), `label`, `days` |
| `GET` | `/api/llm-cost/heatmap` | viewer | Query `source_id`, `scope`, `label`, `days`, `tz_offset_min`. Daily quota peaks |
| `GET` | `/api/llm-cost/spend/daily` | viewer | Query `days`, `window`, `tz_offset_min`. `series` and `bySource` |
| `GET` | `/api/llm-cost/attributed` | viewer, scoped | Query `days` (1 to 90), `tz_offset_min`. `otel` (spend from spans, per instance and workflow), `internal` (`langgraph`, `agentSessions`), `billedByInstance` (billed spend for instances a source is linked to), `reconciliation` (only under `all`) |
| `GET` | `/api/llm-cost/devices` | viewer | Push devices |
| `POST` | `/api/llm-cost/devices` | operator | Body `{name, source_id?, source_name?}`. Returns `token` once and install commands |
| `DELETE` | `/api/llm-cost/devices/{device_id}` | operator | Revoke |
| `GET` | `/api/llm-cost/pricing` | viewer | Price-book status |
| `GET` | `/api/llm-cost/pricing/lookup` | viewer | Query `model` |
| `PUT` | `/api/llm-cost/pricing/overrides` | operator | Body `{model, in, out, local?}`. `local: true` marks a local model |
| `DELETE` | `/api/llm-cost/pricing/overrides/{model}` | operator | Clear an override |
| `POST` | `/api/llm-cost/pricing/refresh` | operator | Refresh the price book |
| `GET` | `/api/llm-cost/lifecycle` | viewer, scoped | Models in use with lifecycle status |
| `GET` | `/api/llm-cost/lifecycle/refs` | viewer, scoped | Query `model`, `instance`. Workflows referencing a model |
| `GET` | `/api/llm-cost/lifecycle/untracked` | viewer, scoped | Models with no catalog entry |
| `POST` | `/api/llm-cost/lifecycle/refresh` | operator | Body `{catalog?, scan?}` |
| `GET` | `/api/llm-cost/lifecycle/overrides` | viewer | Overrides |
| `PUT` | `/api/llm-cost/lifecycle/overrides` | operator | Body `{model, status?, deprecated_on?, retires_on?, replacements?, ignore?, alias_of?, note?}` |
| `DELETE` | `/api/llm-cost/lifecycle/overrides/{model}` | operator | Clear an override |
| `GET` | `/api/llm-cost/settings` | viewer | Thresholds, MQTT, lifecycle settings |
| `PUT` | `/api/llm-cost/settings` | operator; installation administrator to change `mqtt` while it carries a credential | Update settings. MQTT credentials must be `$NAME` references |

## Reliability (`/api/reliability`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/reliability/findings` | viewer, scoped | Query `kind`, `severity`, `instance_id`, `workflow_id`, `tab` (default `changed`), `limit` |
| `GET` | `/api/reliability/findings/{finding_id}` | viewer, scoped | One finding with its dismissal |
| `POST` | `/api/reliability/findings/{finding_id}/dismiss` | operator, scoped | Body `{reason?, days?}`. `chronic_failures` findings require a listed reason and a snooze in days; other kinds reject `days`. Audited |
| `DELETE` | `/api/reliability/findings/{finding_id}/dismiss` | operator, scoped | Remove the dismissal |
| `GET` | `/api/reliability/summary` | viewer, scoped | Counts, last scan, whether a scan runs, thresholds, detector version |
| `GET` | `/api/reliability/workflows/{instance_id}/{workflow_id}/activity` | viewer, scoped | Query `weeks` (2, 4 or 8). Daily series, coverage days, findings |
| `POST` | `/api/reliability/scan` | operator | Query `wait` (default true). Run a scan. 409 while one runs |

## Alerts (`/api/alerts`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/alerts` | viewer, scoped | Alerts |
| `POST` | `/api/alerts/{alert_id}/acknowledge` | operator, scoped | Acknowledge |
| `POST` | `/api/alerts/{alert_id}/snooze` | operator, scoped | Body `{duration_sec}` |
| `GET` | `/api/alerts/workflows/{instance_id}/{workflow_id}/settings` | viewer, scoped | Per-workflow alert settings. `instance_id` accepts `active` |
| `PUT` | `/api/alerts/workflows/{instance_id}/{workflow_id}/settings` | operator, scoped | Body `{failure_alerts}` |
| `GET` | `/api/alerts/workflows/{instance_id}/{workflow_id}/open` | viewer, scoped | Open alerts for a workflow |
| `GET` | `/api/alerts/workflows/{instance_id}/{workflow_id}/owners` | viewer, scoped | Workflow owners |
| `POST` | `/api/alerts/workflows/{instance_id}/{workflow_id}/owners` | operator, scoped | Body `{name, role?, email?, slack_user_id?}` |
| `DELETE` | `/api/alerts/owners/{owner_id}` | operator | Remove an owner |
| `GET` | `/api/alerts/destinations` | viewer | Destinations |
| `POST` | `/api/alerts/destinations` | admin | Body `{type, name, channel?, webhook_url?, url?, enabled?}` |
| `PUT` | `/api/alerts/destinations/{dest_id}` | admin | Update |
| `POST` | `/api/alerts/destinations/{dest_id}/rotate` | admin | Signed webhooks only (409 otherwise). New signing secret, returned once with `previous_valid_until`. Audited |
| `POST` | `/api/alerts/destinations/{dest_id}/test` | admin | Send a test |
| `DELETE` | `/api/alerts/destinations/{dest_id}` | admin | Delete |
| `GET` | `/api/alerts/catch-all` | viewer | Catch-all routing |
| `PUT` | `/api/alerts/catch-all` | admin | Body `{destination_ids, min_severity?}` |
| `GET` | `/api/alerts/subscriptions` | viewer | Subscriptions |
| `POST` | `/api/alerts/subscriptions` | admin | Body `{destination_id, scope_type, scope_id?, kinds?, min_severity?, recoveries?, frequency?}` |
| `DELETE` | `/api/alerts/subscriptions/{sub_id}` | admin | Delete |
| `GET` | `/api/alerts/log` | admin, scoped | Delivery log |
| `POST` | `/api/alerts/deliver` | admin | Run one delivery pass in this process |

## Insights and consumption (`/api/insights`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/insights` | viewer, scoped | Query `range` (`24h`, `7d`, `30d`), `instance_id` (`active`, `all`, id). `all` is the instances of the caller's workspace or org; an id outside that scope is a 404. Executions are read from the instances in scope |
| `POST` | `/api/insights/refresh` | viewer, scoped | Drop the cached payloads of the caller's org |
| `GET` | `/api/insights/consumption/summary` | viewer, scoped | Query `scope_type` (`instance`, `workspace`, `fleet`), `scope_id` |
| `GET` | `/api/insights/consumption/trend` | viewer, scoped | Same query |
| `GET` | `/api/insights/consumption/allowances` | viewer | Allowances |
| `PUT` | `/api/insights/consumption/allowances/{scope_type}/{scope_id}` | operator | Body `{allowance_executions, period_start, period_days, baseline_successful?, baseline_as_of?}`. An instance or workspace must be in the caller's scope (404 otherwise); `fleet/all` is one row for the install and only the install's own org sets it (403). Audited |
| `DELETE` | `/api/insights/consumption/allowances/{scope_type}/{scope_id}` | operator | Remove |
| `POST` | `/api/insights/consumption/refresh` | operator | Refresh every instance |

## Promote (`/api/promote`)

Router-level `trusted`. No per-route role.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/promote/workflows/{instance_id}` | trusted | Workflows on an instance |
| `POST` | `/api/promote/preflight` | trusted | Body `{source_instance_id, target_instance_id, workflow_ids}` |
| `POST` | `/api/promote/auto-provision` | trusted | Body `{target_instance_id, credentials, secret_choices}` |
| `POST` | `/api/promote/run` | trusted | Body `{source_instance_id, target_instance_id, workflow_ids, cred_map?, cred_names?, activate?, name_suffix?, dry_run?, replace?}` |
| `GET` | `/api/promote/runs` | trusted, scoped | Promotion runs |
| `GET` | `/api/promote/runs/{run_id}` | trusted, scoped | One run |
| `POST` | `/api/promote/runs/{run_id}/rollback` | trusted | Roll a run back |

## Templates (`/api/templates`)

Router-level `trusted` and viewer; writes need operator. The instance role a route checks on top (`_authorize_instance`, the role on that instance's workspace) varies and is named in the Tier column as "+ instance role". Rows are held to the caller's org. Scope: "scoped" routes follow the selected workspace (`?workspace=` / `X-AGD-Workspace`); the template, group and rollout lists are the org's, except that a member held to some workspaces sees only templates whose source or a copy is on an instance they reach, group members on those instances (`hidden_members` counts the rest), and rollouts with a target there (other targets left out). Guide: [`templates.md`](templates.md).

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/templates` | viewer | Templates with aggregate copy counters: `link_count`, `in_sync`, `modified` (modified or diverged), `behind` (update available or diverged), `missing`. A diverged copy counts in both `modified` and `behind`; copies in `error` only in `link_count` |
| `POST` | `/api/templates` | operator + viewer on the source | Body `{name, description?, source_instance_id, source_workflow_id, note?}`. Publishes v1; a failed publish leaves no template |
| `GET` | `/api/templates/{id}` | viewer, scoped | Template (with `parameters` and `bundle` options), versions, linked copies (each with its `members`), and `contents`: the latest version's root name, member workflows and Data Tables |
| `PUT` | `/api/templates/{id}/bundle` | operator + operator on the source | Body `{include_subworkflows?: bool, data_tables?: bool, error_workflow?: "instance" \| "bundle" \| "none"}`. What the next published version captures |
| `PUT` | `/api/templates/{id}` | operator | Body `{name, description?}` |
| `DELETE` | `/api/templates/{id}` | operator + operator on the source and on every copy's instance | Delete the template and its links; copies stay on their instances. 409 while a rollout or rollback of it runs |
| `GET` | `/api/templates/{id}/source` | viewer + viewer on the source | Whether the source has unpublished changes, with the diff |
| `POST` | `/api/templates/{id}/versions` | operator + viewer on the source | Body `{note?, force?}`. Publish the source as the next version, with the workflows it calls and its Data Table schemas per the bundle options; returns `members`, `tables`, `bundle_notes` (calls and Data Tables chosen by expression, not followed; n8n API nodes that name a workflow by fixed id, kept as the source instance's id, neither followed nor rewritten) and `stale_parameters`. 400 when a called workflow (or, under the `bundle` error policy, the root's error workflow) is missing on the source, another template already carries one, a Data Table cannot be read, or the bundle passes `AGD_TEMPLATE_BUNDLE_MAX` |
| `GET` | `/api/templates/{id}/versions/{v}` | viewer | A version's definition; `?against=` adds the diff |
| `POST` | `/api/templates/{id}/refresh` | viewer | Re-check every copy now |
| `GET` | `/api/templates/{id}/parameters/candidates` | viewer | `fields`: single-value node fields of the latest version and of its member workflows, each member field carrying `workflow` (the member's key); `workflows`: a separate list of the members `{key, name, role}`; `defaults`: each parameter's default |
| `PUT` | `/api/templates/{id}/parameters` | operator | Body `{parameters: [{key, label, description?, required?, fields: [{node, path, workflow?}]}]}`. `workflow` names a member workflow (its source id). Checked against the latest version |
| `POST` | `/api/templates/{id}/credential-plan` | operator + operator on each target | Body as for preflight. Per target: current credential per slot and the instance's credentials of that type. Writes nothing |
| `POST` | `/api/templates/{id}/preflight` | operator + operator on each target | Body `{version?, instance_ids, group_ids, projects: [{instance_id, project_id, project_name?}], options}`. An instance id (or a whole-instance group member, or a project pick with `project_id` "") means every team project on it; `project_id` `"personal"` is the API key owner's personal project, the only way to target it. `problems` lists picks that cannot be honoured (they stop a rollout) and instances that yielded no project (they do not, while other targets remain); preflight and rollout return 400 when no targets remain. Every instance named, directly or through a group, is authorized before its projects are read. Plan per target (each row carries `project_id`, `project_name` and `target_key`), writes nothing |
| `POST` | `/api/templates/{id}/rollouts` | operator + operator on each target | Same body. Options: `on_local_changes` (`skip`, `merge`, `overwrite`), `canary`, `concurrency`, `activate`, `replace_unmanaged`, `add_marker`, `auto_provision` (install operator), `cred_overrides {target_key: {source_cred_id: cred_id}}`, `params {target_key: {key: value}}`. A target key is the instance id, or `<instance id>:<project id>` for a copy in a project; a project without its own entry uses its instance's |
| `GET` | `/api/templates/rollouts` | viewer, scoped | Rollout history (a rollout is in scope when a target is); `?template_id=` |
| `GET` | `/api/templates/rollouts/{id}` | viewer, scoped | One rollout with its targets; 404 when no target is in scope |
| `POST` | `/api/templates/rollouts/{id}/rollback` | operator + operator on each written target | Roll back every written target (and any a restart interrupted mid-write) and restore each link |
| `GET` | `/api/templates/badges` | viewer, scoped | Copies and template sources for the Workflows pills; `?instance_id=active` |
| `GET` | `/api/templates/summary` | viewer, scoped | Copy counts and the most-changed drifted copies, for the Overview tile |
| `GET` | `/api/templates/links/{id}` | viewer + viewer on the instance | One copy: local diff, pending update, merge conflicts, customer values; for a bundle `members` (each member copy's local diff, or `missing`) and `member_updates` |
| `PUT` | `/api/templates/links/{id}/params` | operator + operator on the instance | Body `{values}`. Write the copy's customer values now (merge on its version) |
| `GET` | `/api/templates/links/{id}/credentials` | viewer + viewer on the instance | The copy's credential slots, what each points at, and the options on its instance |
| `PUT` | `/api/templates/links/{id}/credentials` | operator + operator on the instance | Body `{credentials: {source_cred_id: cred_id}, activate?}`. Write the picks now (merge on its version); `credentials` may be empty with `activate` to only activate a copy whose credentials are all set |
| `POST` | `/api/templates/links/{id}/update` | operator + operator on the instance | Body `{mode}` (`merge`, `overwrite`). Bring the copy to the latest version |
| `POST` | `/api/templates/links/{id}/adopt` | operator + viewer on the instance | Body `{note?}`. Publish the copy as the next version (holds the template like a rollout) |
| `POST` | `/api/templates/links/{id}/pin` | operator + operator on the instance | Body `{pinned}` |
| `DELETE` | `/api/templates/links/{id}` | operator + operator on the instance | Stop tracking the copy |
| `GET` | `/api/templates/groups` | viewer | Instance groups |
| `POST` | `/api/templates/groups` | operator + viewer on each member | Body `{name, description?, color?, instance_ids, members?: [{instance_id, project_id, project_name?}]}`. A group lists `members` (each with `instance_name`) and `instance_ids` (the distinct instances) |
| `PUT` | `/api/templates/groups/{id}` | operator + viewer on each member | Same body. Members outside the caller's scope are kept, not dropped |
| `DELETE` | `/api/templates/groups/{id}` | operator | Delete the group; instances are not affected. 403 for a member when it holds instances outside their workspaces |
| `GET` | `/api/templates/instances` | viewer, scoped | Instances with their groups, for the target picker |
| `GET` | `/api/templates/instances/{id}/projects` | viewer, scoped + viewer on the instance | The instance's n8n projects `[{id, name, type}]`, team projects first. `projects` is null with a `note` when the instance cannot list them (no paid plan, or the key lacks `project:list`) |

## Backups (`/api/backups`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/backups/settings` | operator | Schedule and offsite settings |
| `PUT` | `/api/backups/settings` | operator | Body `{enabled?, interval_hours?, retention?, active_only?, remote?}` |
| `POST` | `/api/backups/test-remote` | operator | Put and delete probe against the offsite destination |
| `GET` | `/api/backups` | operator, scoped | Backups |
| `POST` | `/api/backups/run` | operator | Run a backup now |
| `GET` | `/api/backups/{instance_id}/{filename}` | operator | Download |
| `DELETE` | `/api/backups/{instance_id}/{filename}` | operator | Delete |

## Containers (`/api/containers`)

Router-level `trusted` plus host selection: every route accepts `?host=<id>`. Only the routes marked operator add a role. Omitted: `/status`, `/projects`, `/images`, `/host-aliases`, `/public-host`, `/templates`, `/{container_id}/inspect`.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/containers/hosts` | trusted | The local daemon plus registered hosts |
| `POST` | `/api/containers/hosts` | operator | Body `{name, kind, url, public_host?, ssh_key_ref?, ssh_socket?, tls_ca_ref?, tls_cert_ref?, tls_key_ref?, notes?}` |
| `PUT` | `/api/containers/hosts/{host_id}` | operator | Update |
| `DELETE` | `/api/containers/hosts/{host_id}` | operator | Archive |
| `POST` | `/api/containers/hosts/{host_id}/test` | operator | Connect and read the daemon's info |
| `GET` | `/api/containers` | trusted | Containers |
| `POST` | `/api/containers/deploy` | trusted | Body `{template_id, fields}`. Returns a deploy id |
| `GET` | `/api/containers/deploy/{deploy_id}/progress` | trusted | SSE stream of deploy events |
| `GET` | `/api/containers/{container_id}/logs` | trusted | SSE stream of logs |
| `POST` | `/api/containers/{container_id}/{action}` | trusted | Container action |
| `POST` | `/api/containers/{container_id}/recreate` | trusted | Pull the image and recreate |
| `DELETE` | `/api/containers/{container_id}` | trusted | Stop and remove a container |
| `GET` | `/api/containers/bundle/{bundle_id}` | trusted | Bundle members and metadata |
| `POST` | `/api/containers/bundle/{bundle_id}/recreate` | trusted | Recreate every member |
| `DELETE` | `/api/containers/bundle/{bundle_id}` | trusted | Remove every member and the bundle network |
| `POST` | `/api/containers/bundle/{bundle_id}/sandbox-probe` | operator | Create a sandbox through the bundle's sandbox API, run a command, delete it |
| `POST` | `/api/containers/bundle/{bundle_id}/searxng-probe` | operator | One JSON search against the bundle's searxng member |

## Kubernetes (`/api/k8s`)

Router-level `trusted`. Omitted: none.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/k8s/status` | trusted | Tool availability |
| `GET` | `/api/k8s/clusters` | trusted | Registered clusters |
| `POST` | `/api/k8s/clusters` | operator | Body: `name`, `auth` (`kubeconfig` default, or `aws-iam` with `aws_region`, `aws_cluster_name`, `aws_access_key_ref`, `aws_secret_key_ref`), `kubeconfig_ref`, `context`, `namespace_prefix`, `ingress_class`, `cert_issuer`, `cert_arn`, `storage_class`, `host_suffix`, `secrets` |
| `PUT` | `/api/k8s/clusters/{cluster_id}` | operator | Update |
| `DELETE` | `/api/k8s/clusters/{cluster_id}` | operator | Archive |
| `POST` | `/api/k8s/clusters/{cluster_id}/test` | operator | Reach the API server and check what the credential may do |
| `POST` | `/api/k8s/kubeconfig/inspect` | operator | Non-secret facts about a kubeconfig or a `$ref` |
| `POST` | `/api/k8s/plan` | operator | Body `{cluster_id, fields}` |
| `POST` | `/api/k8s/deploy` | operator | Body `{cluster_id, fields}` |
| `GET` | `/api/k8s/clusters/{cluster_id}/releases` | trusted | Releases |
| `GET` | `/api/k8s/clusters/{cluster_id}/releases/{release}` | trusted | Release status |
| `POST` | `/api/k8s/clusters/{cluster_id}/releases/{release}/rollback` | operator | Body `{revision?}` |
| `DELETE` | `/api/k8s/clusters/{cluster_id}/releases/{release}` | operator | Uninstall |
| `POST` | `/api/k8s/clusters/{cluster_id}/releases/{release}/adopt` | operator | Body `{namespace?}`. Record a release deployed outside the dashboard |
| `POST` | `/api/k8s/clusters/{cluster_id}/releases/{release}/register` | operator | Body `{api_key, name?, url?, color?}`. Register the release as an instance |

## Admin (`/api/admin`)

`trusted` on the whole router. In `local` and `cloud` mode a role tier applies on top (`_tier` in `router.py`, `require_install_role` in `backend/roles.py`): the Secrets view reads (`GET /secrets*`, `/secret-templates`, `/infisical/status`, `/infisical/folders`, `/infisical/secrets`) and `POST /assistant/test` need operator; every other route needs admin. A session counts only when its org is `default`, so a cloud tenant reaches none of them. The admin bearer is admin. Edge mode is unchanged. The Tier column below shows the edge-mode tier. Omitted: `POST /api/admin/assistant/test`, `GET /api/admin/secret-templates`, `GET /api/admin/env`, `POST /api/admin/setup-complete`.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/admin/users` | trusted | Entries of `data/users.json` (username, display name, role) |
| `POST` | `/api/admin/users` | trusted | Body `{username, password, role, display_name?}`. Writes `data/users.json`, which the auth bootstrap imports at boot |
| `DELETE` | `/api/admin/users/{username}` | trusted | Remove an entry |
| `GET` | `/api/admin/secrets` | trusted | Secret names and hints, never values |
| `GET` | `/api/admin/secrets/refs` | trusted | `$ref` list for dropdowns; a compound secret gives one ref per field |
| `POST` | `/api/admin/secrets` | trusted | Body `{name, value}` or `{name, type, fields}` |
| `POST` | `/api/admin/secrets/promote` | trusted | Promote a raw value to the store and return its `$VAR` ref |
| `DELETE` | `/api/admin/secrets/{name}` | trusted | Delete a secret and its scope |
| `GET` | `/api/admin/secrets/{name}/scope` | trusted | Instance scope; empty list means all instances |
| `PUT` | `/api/admin/secrets/{name}/scope` | trusted | Set the instance scope |
| `POST` | `/api/admin/reset` | trusted | Reset the configuration |
| `POST` | `/api/admin/api-keys` | trusted | Body `{name, scope?}`. Create a public API key in org `default`. Returns `key` once |
| `GET` | `/api/admin/api-keys` | trusted | Keys of org `default`, metadata only |
| `DELETE` | `/api/admin/api-keys/{key_id}` | trusted | Disable a key |
| `GET` | `/api/admin/infisical/status` | trusted | Whether Infisical is configured |
| `GET` | `/api/admin/infisical/folders` | trusted | Folders under a path |
| `GET` | `/api/admin/infisical/secrets` | trusted | Secrets under a path |
| `POST` | `/api/admin/infisical/secrets` | trusted | Create a secret |
| `PATCH` | `/api/admin/infisical/secrets/{name}` | trusted | Update a secret |
| `DELETE` | `/api/admin/infisical/secrets/{name}` | trusted | Delete a secret |
| `POST` | `/api/admin/infisical/secrets/{name}/rotate` | trusted | Generate a new random token, store it, return it once |

## Modules (`/api/modules`)

Router-level viewer. Community module routes under `/api/<module_id>/` get the host floor from `backend/modules/_runtime/identity.py`: reads viewer, writes operator, raised by the module manifest.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/modules` | viewer | Registered modules with manifest and status |
| `GET` | `/api/modules/nav` | viewer | Nav entries |
| `GET` | `/api/modules/bundled` | viewer | First-party modules in the repo's `modules/` tree, with install state |
| `GET` | `/api/modules/fleet-health` | viewer | Fleet-health rows contributed by community modules |
| `GET` | `/api/modules/isolation` | viewer | Isolation tier and how it resolves |
| `POST` | `/api/modules/isolation` | operator | Persist the tier; applied on restart |
| `GET` | `/api/modules/{module_id}` | viewer | One module |
| `POST` | `/api/modules/discover` | operator | List installable modules in a repo |
| `POST` | `/api/modules/inspect` | operator | Dry run: download, scan, report |
| `POST` | `/api/modules/install` | operator | Install after inspection and consent |
| `GET` | `/api/modules/{module_id}/endpoints` | viewer | Effective `http.request` endpoint config |
| `PUT` | `/api/modules/{module_id}/endpoints/{endpoint_id}` | operator | Update an endpoint |
| `POST` | `/api/modules/{module_id}/endpoints/{endpoint_id}/repin` | operator | Re-pin an endpoint |
| `DELETE` | `/api/modules/{module_id}` | operator | Uninstall a community module |

Static files: `/modules/{module_id}/static/{file_path}`.

## Agent fleet (`/api/langgraph`)

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/langgraph/status` | session | Whether the fleet and the agent builder are shown, and why |
| `GET` | `/api/langgraph/agents` | session | Agent catalog |
| `GET` | `/api/langgraph/agents/{agent_id}/graph` | session | Nodes and edges of an agent |
| `GET` | `/api/langgraph/tools` | session | Tools a workspace agent can declare |
| `POST` | `/api/langgraph/agents` | operator | Register or update an operator-authored agent |
| `DELETE` | `/api/langgraph/agents/{agent_id}` | operator | Archive a workspace agent. Built-ins cannot be removed |
| `POST` | `/api/langgraph/triage` | session, scoped | Body `{agent_id?, error_id?, execution_id?, prompt?}`. Start a run |
| `POST` | `/api/langgraph/runs/{run_id}/resume` | session | Body `{action?, edited?, mode?, choice?}`. Resume a run parked at a human-approval interrupt |
| `GET` | `/api/langgraph/runs` | session, scoped | Runs |
| `GET` | `/api/langgraph/runs/{run_id}` | session, scoped | One run |
| `DELETE` | `/api/langgraph/runs/{run_id}` | session | Delete a run |
| `GET` | `/api/langgraph/settings` | session | Provider, key reference and per-agent models |
| `PUT` | `/api/langgraph/settings` | admin | Body `{provider?, api_key_ref?, models?}` |

## Agent sessions and builder (`/api/agents`)

Router-level `trusted`. Internal to the UI and Claude Code hooks: `/events`, `/sessions`, `/live`, `/runs/*`, `/gc`, `/pydantic/run`, `/workflows`, `/builder/*` are omitted.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/agents/{slug}/bindings` | trusted + key:read | The agent's bindings |
| `POST` | `/api/agents/{slug}/bindings` | trusted + key:trigger | Replace the bindings |
| `POST` | `/api/agents/{slug}/bindings/resolve` | trusted + key:trigger | Resolve bindings against live infrastructure |
| `POST` | `/api/agents/{slug}/bindings/{category}` | trusted + key:trigger | Append one binding. 409 on alias collision |
| `DELETE` | `/api/agents/{slug}/bindings/{category}/{alias}` | trusted + key:trigger | Remove one binding |

## Assistant and MCP servers (`/api/assistant`, `/api/mcp`)

Omitted: `/api/assistant/models`, `/test`, `/test-creds`.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/assistant/model-defaults` | session | The model ids the app picks for itself: `providers` (default per assistant provider), `agent`, `agent_write`, `agent_pydantic_ai`, `reviewer` |
| `POST` | `/api/assistant/chat` | operator | Send a message to the assistant |
| `POST` | `/api/assistant/tools/confirm` | operator | Run a state-changing tool call the assistant proposed |
| `POST` | `/api/assistant/tools/reject` | operator | Discard a proposed tool call |
| `POST` | `/api/assistant/jobs` | operator | Save the per-surface agents |
| `GET` | `/api/assistant/config` | session | Configuration, keys masked |
| `POST` | `/api/assistant/config` | session | Save configuration |
| `GET` | `/api/assistant/baseline` | session | The constitution |
| `PUT` | `/api/assistant/baseline` | session | Replace the constitution body |
| `GET` | `/api/assistant/files` | session | Knowledge files |
| `POST` | `/api/assistant/files` | session | Upload a knowledge file (text formats, 20 MB total cap) |
| `DELETE` | `/api/assistant/files/{filename}` | session | Delete a knowledge file |
| `GET` | `/api/mcp/servers` | session | MCP servers, tokens masked |
| `POST` | `/api/mcp/servers` | session | Add a server |
| `PUT` | `/api/mcp/servers/{server_id}` | session | Update |
| `DELETE` | `/api/mcp/servers/{server_id}` | session | Remove |
| `POST` | `/api/mcp/servers/{server_id}/test` | session | Test the connection |
| `GET` | `/api/mcp/servers/{server_id}/tools` | session | Tools on one server |
| `GET` | `/api/mcp/tools` | session | All tools visible to the active instance |

## Dashboard MCP server (`/api/mcp-dashboard`)

Streamable-HTTP MCP endpoint (`backend/modules/dashboard_mcp/server.py`). On the open list; the transport gate decides.

| Item | Value |
|---|---|
| Allowed | `DASHBOARD_MCP_TOKEN` bearer, or an operator (in `local` and `cloud` mode: of org `default`, because the tools read install-wide data), or an `edge` mode install with `AGD_REQUIRE_AUTH` off |
| Refused | 401 with no identity, 403 below operator |
| Probe | `GET /api/mcp-dashboard/_meta/ping` returns `{ok, auth}` |
| Tools | `list_workflows`, `get_workflow`, `list_executions`, `list_errors`, `list_n8n_instances`, `list_secrets_metadata`, `list_mcp_servers`, `list_messages`, `get_status`, `search_notes`, `read_note`, `write_note`, `append_note`, `list_backlinks`, `list_note_tags`, `search_context`, `list_knowledge_sources`, `search_knowledge` |

## Notes, knowledge, second brain

`/api/notes` needs a viewer on every route and an operator to write, append, archive or reindex; the prefix answers 404 when the `harness` feature is off. `/api/knowledge` and `/api/second-brain` have no role dependency.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/notes/tree` | session | Vault tree |
| `GET` | `/api/notes/search` | session | Search notes |
| `GET` | `/api/notes/tags` | session | Tags in use |
| `POST` | `/api/notes/reindex` | session | Rebuild the full-text index from disk |
| `GET` | `/api/notes/{path}` | session | Read a note |
| `PUT` | `/api/notes/{path}` | session | Write a note |
| `POST` | `/api/notes/{path}/append` | session | Append to a note |
| `DELETE` | `/api/notes/{path}` | session | Delete a note |
| `GET` | `/api/notes/{path}/backlinks` | session | Notes linking to this one |
| `GET`, `POST` | `/api/knowledge/sources` | session | List or create knowledge sources |
| `GET`, `PUT`, `DELETE` | `/api/knowledge/sources/{source_id}` | session | Read, update, delete a source |
| `POST` | `/api/knowledge/sources/{source_id}/test` | session | Test a source |
| `GET` | `/api/knowledge/search` | session | Fan-out search; `sources` is a comma-separated list of names |
| `GET` | `/api/knowledge/connectors` | session | MCP servers with their `knowledge_enabled` flag |
| `PUT` | `/api/knowledge/connectors/{server_id}` | session | Toggle `knowledge_enabled` |
| `GET`, `PUT` | `/api/knowledge/instructions` | session | The routing-guide markdown |
| `GET` | `/api/second-brain/search`, `/recent`, `/stats` | session | Search and stats across the local context |
| `POST` | `/api/second-brain/quick-note` | session | Write a quick note |

## Agent Vault (`/api/vault`)

Client for the vault sidecar. No route dependency.

| Verb | Path | Tier | Summary |
|---|---|---|---|
| `GET` | `/api/vault/status` | session | Whether the sidecar is reachable and initialized |
| `POST` | `/api/vault/bootstrap` | session | First boot: register the owner account, push default services |
| `POST` | `/api/vault/refs` | session | Resolve a secret from the local store or Infisical and push it to the vault as a credential |
| `GET` | `/api/vault/services` | session | Service definitions |
| `POST` | `/api/vault/services` | session | Create or update a service definition |
| `DELETE` | `/api/vault/services/{host}` | session | Remove a service definition |
| `GET` | `/api/vault/credentials` | session | Credential key names, never values |
| `GET` | `/api/vault/audit` | session | Tail of the vault request log |

## Other modules

No route dependency on any of these (tier `session`). Listed so the surface is complete; they serve the UI.

| Module | Routes |
|---|---|
| Notifications | `POST /api/notifications/send` (`{event_class, text, blocks?, embeds?, thread_ts?}`), `GET /api/notifications/config`, `PATCH /api/notifications/config/{event_class}`, `POST /api/notifications/test/{event_class}`. The three writes need an installation operator (in edge mode with the gate off, the admin bearer) |
| Themes | `GET /api/themes`, `GET /api/themes/{theme_id}`, `POST /api/themes/active/{theme_id}`. Four built-in themes only; a retired id on `GET` returns its replacement, and `active` accepts the four built-in ids and needs the operator role |
| Telemetry | `POST /api/telemetry/terminal/session`, `GET /api/telemetry/admin` |
| Agent chat | `POST /api/agent_chat/investigate` (hand an alert to the default fleet agent for triage; the result is posted to Slack) |
