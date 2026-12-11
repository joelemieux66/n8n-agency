Last updated: 2026-11-25

# Security model

n8n Agency stores encrypted credentials, proxies to n8n and calls LLM providers on the operator's behalf. This page covers sign-in, roles, what is encrypted and with which key, the ingest endpoints, and the known gaps.

## Sign-in modes

`AGD_AUTH_MODE` selects one of three modes (`backend/auth/mode.py`). Unset or unknown values run as `edge`; an unknown value logs one warning. The startup log prints `auth mode: <mode>`.

| Mode | Identity | Accounts | Use for |
|---|---|---|---|
| `edge` (default) | Header from a trusted reverse proxy, or the `AGD_ADMIN_TOKEN` bearer | None | An install that sits behind an authenticating proxy |
| `local` | Session cookie from a password, OIDC or SAML login | Postgres, no signup | A self-hosted install with its own login page |
| `cloud` | `local` plus signup, Google, Microsoft and GitHub sign-in, several orgs per user | Postgres | Not supported in this release. Refuses to start unless `AGD_ALLOW_CLOUD_MODE=true` (development and tests only) |

The `AGD_ADMIN_TOKEN` bearer is admin in every mode. Treat it as a root credential. It is compared in constant time.

## Edge mode

There are no accounts. `backend/auth_gate.py` and `backend/roles.py` decide per request.

- `AGD_REQUIRE_AUTH=false` (default): the app refuses to start, since 2026-11-24 (`backend/startup_checks.py`). The log line `Startup refused` names the three ways out: `AGD_AUTH_MODE=local`, `AGD_REQUIRE_AUTH=true`, or the opt-out `AGD_ALLOW_OPEN_EDGE=true`.
- `AGD_REQUIRE_AUTH=false` with `AGD_ALLOW_OPEN_EDGE=true`: an open install. Every caller that reaches the port is an operator, with no login, and the app logs a startup warning. What an operator can do: add, edit and remove instances and workspaces, run and change workflows, promote, back up, read errors and traces. What answers 403 without the `AGD_ADMIN_TOKEN` bearer: everything that needs an installation administrator or an installation identity. The list, and how the browser sends the bearer, is under [Installation administration on an open install](#installation-administration-on-an-open-install). `AGD_EDGE_ADMINS` has no effect while the gate is off, and since 2026-11-25 neither do the edge headers: a caller that sends `X-Forwarded-User` or `Cf-Access-Authenticated-User-Email` with a listed name is an operator and a member of `default`, like every other caller. Use this only on a port nothing else can reach. The dashboard-only `docker-compose.yml` sets the opt-out because it publishes on `127.0.0.1`; `docker-compose.test.yml` and `docker-compose.sandbox-local.yml` do the same.
- `AGD_REQUIRE_AUTH=true`: every `/api/*` request needs `Cf-Access-Authenticated-User-Email` or `X-Forwarded-User`, or `Authorization: Bearer <AGD_ADMIN_TOKEN>`. Anything else gets `401 Authentication required` from the session middleware (`backend/auth/middleware.py`), before any router runs. The paths that authenticate on their own stay open, the same list as in local mode: `/api/auth/*`, `/api/v1/*`, `/api/mcp-dashboard`, `/api/otel/v1`, `/api/llm-cost/ingest`, `/api/errors/webhook`, `/api/messages/webhook`, `/api/n8n/events/ingest/*`. A CORS preflight (`OPTIONS`) passes. With `AGD_EDGE_SECRET` set, the two identity headers count only on a request that also carries `X-AGD-Edge-Secret` with that value; have the proxy add it, so a client that reaches the port some other way (another container on the same network) cannot assert an identity. The enterprise stack sets it in Caddy. The `/ws` upgrade needs an identity too and closes with code 4401 without it. The page shell, `/js/*`, `/css/*` and module static files are served without an identity.

| Caller | Role |
|---|---|
| `AGD_ADMIN_TOKEN` bearer | admin |
| Edge identity listed in `AGD_EDGE_ADMINS` (comma-separated, case-insensitive) | admin |
| Any other edge identity | operator |
| No identity, `AGD_REQUIRE_AUTH` off, `AGD_ALLOW_OPEN_EDGE=true` | operator, never installation administrator |
| No identity, `AGD_REQUIRE_AUTH` on | refused, 401 |

The app does not verify the edge headers. It trusts whatever arrives. The proxy must strip client-supplied copies of both headers and the app port must be reachable only through that proxy. On a direct bind, use the bearer and do not rely on headers.

The shipped proxies strip both headers from client requests since 2026-11-24: `deploy/enterprise-stack/caddy/Caddyfile` (`request_header -X-Forwarded-User`, `-Cf-Access-Authenticated-User-Email`, inside a `route` block so a `forward_auth` step can follow them) and the `entstack-platform` chart (Traefik `Middleware` `entstack-strip-identity`, on while `ingress.stripIdentityHeaders` is true and the ingress class is `traefik`). `deploy/local-podman/edge/Caddyfile` already replaced them. With another ingress class the chart strips nothing: do it at that ingress. An authenticating proxy that sits in front of the shipped proxy and sets one of the headers has it stripped as well; move the authentication behind the strip, or turn the strip off and make sure only that proxy can reach the shipped one.

Account endpoints (`/api/auth/login`, `/api/auth/setup`, `/api/auth/me` and the rest of `/api/auth/*` that need a session) answer `409 auth_mode_edge` in this mode.

### Installation administration on an open install

On an open install (`AGD_REQUIRE_AUTH=false` with `AGD_ALLOW_OPEN_EDGE=true`) every caller is an operator and nobody is an installation administrator. The surfaces in the table below answer 403. The detail starts with `Installation administrator required` (or `Installation identity required` for the routes that need an installation operator) and then names the way forward. There are two:

1. **The admin token.** Send `Authorization: Bearer <AGD_ADMIN_TOKEN>`. In the browser, since 2026-11-24: open the account menu at the bottom of the sidebar and choose **Unlock installation administration**, or use the notice that appears when a page is refused. The dialog has one password field. The app checks the token against `GET /api/auth/state` before it keeps it, holds it in the memory of that page, and sends it as a header on the page's own requests to `/api/` on the same origin. It is not written to `localStorage`, `sessionStorage`, a cookie or a URL, and it is not logged. It is gone when the page reloads or closes, when you choose **Lock** in the same menu, and when the server refuses it.
2. **Accounts.** Set `AGD_AUTH_MODE=local`, restart, create the owner at `/login`. Owners and admins of the install's organization are installation administrators.

If `AGD_ADMIN_TOKEN` is not set, the first way cannot work. The 403 detail then says `AGD_ADMIN_TOKEN is not set`, and the account menu, the notice and the setup wizard say that installation administration needs `AGD_ADMIN_TOKEN` set, or `AGD_AUTH_MODE=local`. They offer no token field.

What the UI reads to decide: `GET /api/auth/state` and the `auth` block of `GET /api/status` carry `open_edge`, `install_admin` (whether this request is an installation administrator) and, on an open install only, `admin_token_configured`. All three are booleans. The token is never in a response.

Limits of the unlock:

- **The WebSocket stays an operator.** A browser cannot set a header on the `/ws` upgrade, and the token is never put in the socket URL. An unlocked page gets no live agent run events (`langgraph:run`, `agent.started`, `agent.completed`); the Agents views show runs when they load.
- **Event streams.** Deploy progress and container logs are read with `fetch` while unlocked, because `EventSource` cannot send a header. Such a stream does not reconnect on its own.
- **Community module frames** do not get the token. Their calls to the app go through the module bridge without it.
- **One page.** A second tab is locked until it is unlocked too.

Surfaces that need the admin token on an open install, read from the routes that use `require_install_admin`, `require_install_role` and `is_install_admin` in `backend/`:

| Surface | Routes | Without the token |
|---|---|---|
| Setup wizard | Stack deploy (`/api/containers/*`), the Secrets step (`POST /api/admin/secrets`), the AI assistant step (`/api/assistant/config`, `/api/assistant/models`, `POST /api/admin/assistant/test`), the credential sync step (`/api/n8n-credentials/{id}/mirror`), `POST /api/admin/setup-complete`, the legacy `POST /api/n8n/setup` | The Welcome step names the two ways forward before any of these. Connecting an n8n you already run works as an operator: the typed API key is stored encrypted on the instance, not as a named secret |
| Secrets | `/api/admin/secrets*`, `/api/admin/secret-templates`, `/api/admin/infisical/*`, Agent Vault `/api/vault/*` | 403. A `$NAME` reference cannot be picked for an instance key either |
| Settings under `/api/admin` | API keys, users, the environment view, reset | 403 |
| Containers and Docker hosts | `/api/containers/*`, including status, templates, deploy, logs | 403; the wizard does not ask for Docker status |
| Kubernetes | `/api/k8s/*` | 403 |
| Modules | Install, remove, isolation and endpoint routes under `/api/modules` | The module list and bundled list still load |
| MCP servers | `/api/mcp/*` | 403 |
| Assistant settings | `/api/assistant/config`, `/jobs`, `/models`, `/test`, `/test-creds`, `/baseline`, `/files`, and `/api/knowledge/*` | Chat with the configured model still works |
| Harness vault and Second Brain | `/api/notes/*`, `/api/second-brain/*` | 403 |
| Agents | Sessions, runs, garbage collection and Agent Builder files under `/api/agents`; tools, register, delete, graph, triage, runs and settings under `/api/langgraph` | The agent catalog still loads. Triage with AI on the Errors view is refused |
| Backup settings | `/api/backups/settings`, `/api/backups/test-remote`, `/api/backups/run` | Listing, downloading and deleting a snapshot of an instance still work |
| Notification routes | `POST /api/notifications/send`, `PATCH /api/notifications/config/{class}`, `POST /api/notifications/test/{class}` | Reading the routes works |
| Credential sync and provisioning | `mirror`, `refresh-schemas` and delete under `/api/n8n-credentials/{id}`, `POST /api/promote/auto-provision` | Promotion itself works; creating target credentials from stored secrets is refused |
| Organisation | Members, invites, domains, the identity provider, API keys and ingest tokens under `/api/orgs/default` | 403. `GET /api/orgs/default` still answers, with `my_role: member` |
| Instance placement and references | `runtime` and `deploy_ref` on an instance, a secret reference in its topology, a `$NAME` or pre-encrypted API key, `POST /api/n8n/instances/{id}/assistant/probe` | A plain external instance with a typed key works |
| Stored secrets picked by name | A `$NAME` on an LLM Cost source or the LLM Cost MQTT login, in the settings of an n8n External Secrets connection, as the n8n OIDC client secret | 403 for the reference. A source with no credential and a typed provider setting or client secret work. See [Secret references](#secret-references) |
| Dashboard MCP | `/api/mcp-dashboard` | `DASHBOARD_MCP_TOKEN` opens it as before |

## Local mode

Accounts live in Postgres (migrations 015 to 019). `backend/auth/middleware.py` runs outermost.

- **Gate.** Every `/api/*` request needs a live session cookie, the admin bearer, or a path that authenticates on its own: `/api/auth/*`, `/api/v1/*` (API key), `/api/mcp-dashboard` (its token), `/api/otel/v1` (OTLP receiver), `/api/llm-cost/ingest`, `/api/errors/webhook`, `/api/messages/webhook`, `/api/n8n/events/ingest/*`. Anything else answers `401 login_required` and the frontend sends the browser to `/login`. `/ws` closes with code 4401 without a session. Edge headers grant nothing.
- **Session.** Opaque 256-bit cookie, stored as its SHA-256 in `sessions`. The cookie is `__Host-agd_session` (Secure) when `AGD_PUBLIC_URL` is https, `agd_session` otherwise; HttpOnly, SameSite=Lax. Password sessions idle out after 12 h and end after 30 d (`AGD_SESSION_IDLE_SEC`, `AGD_SESSION_MAX_SEC`). `last_seen_at` is written at most every 5 minutes.
- **CSRF.** An unsafe method that carries a session cookie must send an `Origin` (else `Referer`) equal to an allowed origin: `AGD_PUBLIC_URL`, `AGD_CORS_EXTRA_ORIGINS`, the request's own host, or, with `AGD_TRUST_FORWARDED_FOR=true`, `X-Forwarded-Proto` plus `X-Forwarded-Host`. Otherwise `403 csrf_origin_mismatch`. Bearer and API-key callers send no cookie and skip the check. The SAML `/acs` and `/slo` endpoints are exempt; their XML signature is the proof.
- **Passwords.** Argon2id (time cost 3, 64 MiB, parallelism 1). Length 12 to 256, no email local part or org name inside, Have I Been Pwned range check (`AGD_HIBP_CHECK`, default on, fails open when the service is unreachable). Legacy `pbkdf2_sha256` hashes imported from `users.json` verify and are rehashed on the next login.
- **Throttles.** 5 failures in 15 minutes lock the account for 15 minutes. The lock doubles for each further 5 failures inside 24 hours, capped at 4 hours. `AGD_LOGIN_IP_RATE` (default 20) caps attempts per minute per client IP, per process. `AGD_TRUST_FORWARDED_FOR` (default off) says a proxy in front sets the forwarded headers: `X-Forwarded-For` is then the client IP for this limit, and `X-Forwarded-Host` counts for the CSRF and `/ws` origin checks.
- **Step-up.** A session is fresh for 15 minutes after an interactive authentication. Password change, email change, alias removal, removing a linked identity and every MFA change answer `403 step_up_required` outside that window; `POST /api/auth/reauth` restarts it. Since 2026-11-25 a wrong password or code on `/reauth`, `/mfa/disable`, `/mfa/recovery/regenerate` and `/password/change` is counted per user, apart from sign-in failures: the fifth inside 15 minutes ends that session and the four routes answer `429 too_many_attempts` for 15 minutes. A correct step-up clears the count. Sign-in is not locked by it.
- **Roles.** Org `owner` and `admin` are workspace admin everywhere. A `member` carries a role per workspace, with `*` as the wildcard; under the `all` scope the lowest of its roles applies. A user without a membership, and a `member` with no entry for the requested workspace, have no workspace role (`backend/auth/access.py`). Renaming or archiving a workspace needs operator on that workspace, whichever one the request selected (since 2026-11-25).
- **Invites.** Local installations return the link to the inviting administrator for manual delivery. Cloud installations deliver it only by email. The application omits the link from its logs.
- **Email.** `AGD_EMAIL_PROVIDER` is `none`, `smtp` or `resend`. `AGD_SMTP_PASSWORD` and `AGD_RESEND_API_KEY` take a value or a `$REF`.

### Org single sign-on (OIDC)

- One IdP per org (`idps`). The tenant’s literal client secret is encrypted in its IdP configuration. Re-enter it when changing the provider endpoints. Redirect URI `/api/auth/oidc/{org}/callback`; direct entry `/login/sso/{org}`. The `next` path after sign-in must start with one `/` and hold no backslash or control character; anything else becomes `/`.
- Authorization code with PKCE (S256). The `state` is a single-use `auth_tokens` row (10 minutes) that also travels in the `agd_oidc` cookie, so a callback is bound to the browser that started it. The ID token is checked for signature against the discovery JWKS, `iss`, `aud`, `nonce`, `exp` and `iat`.
- `group_role_map` rules are evaluated on every SSO login. The first match sets the org role (`admin` or `member`; never `owner`) and marks the membership `managed_by = idp`.
- Domains are claimed with a TXT record at `_agd-verify.<domain>`. `sso_mode = required` needs a verified domain, an enabled IdP and a successful admin test within 24 hours. Under `required`, password and social logins for a verified-domain address answer `403 sso_required`, and an existing such session is revoked on its next request. Owners keep password sign-in while `sso_breakglass_owners` is on (default).
- SSO sessions idle out after 8 h and end after 24 h. Owners may set `session_idle_sec` and `session_max_sec` per org (5 minutes to 30 days; in `cloud` never above the install defaults).

### Org SAML

- The org IdP may be SAML 2.0 (`kind = saml`). SP metadata at `/api/auth/saml/{org}/metadata`, ACS `/api/auth/saml/{org}/acs`, SLO `/api/auth/saml/{org}/slo`. The SP private key is in the secret store as `$SAML_SP_KEY_<org>`.
- The AuthnRequest is signed (RSA-SHA256, redirect binding). The ACS checks the assertion signature, issuer, audience, destination (built from `AGD_PUBLIC_URL`, not request headers), `InResponseTo`, the validity window with the IdP's `clock_skew_sec`, and refuses a replayed assertion ID.
- IdP-initiated login is off by default (`allow_idp_initiated`). Unsigned logout messages are refused.

### Two-factor authentication

- TOTP (30 s, 6 digits). The secret is Fernet-encrypted with the install key in `users.mfa_secret_enc`. Ten single-use recovery codes are stored as Argon2id hashes.
- With MFA on, `POST /api/auth/login` answers `{"mfa_required": true, "challenge"}` and `POST /api/auth/mfa/verify` completes it. Wrong codes count toward the account lockout.
- `orgs.mfa_required` holds a password session without a factor at `403 mfa_enrollment_required` on every `/api/*` route except `/api/auth/*`. OIDC and SAML sessions satisfy it.

## Cloud mode

Cloud mode is not supported in this release. Since 2026-11-24 the app refuses to start with `AGD_AUTH_MODE=cloud` (`check_cloud_mode` in `backend/startup_checks.py`) and exits before it opens the database. `AGD_ALLOW_CLOUD_MODE=true` starts it anyway and logs a warning at every start; use that for development and tests only. The code is unchanged and does the following.

Everything in local mode, plus:

- **Signup.** `POST /api/auth/signup` creates a `pending_verification` user and mails a one-hour enrollment link. The mailbox holder chooses the account password when redeeming it. A pending account cannot sign in and is purged after 7 days, at boot.
- **Social sign-in.** Google and Microsoft run as OIDC IdPs, GitHub as OAuth2. Credentials come from `AGD_SOCIAL_*` (secrets as values or `$REF`). All three require a verified address. A social login still faces the account's own TOTP challenge and is refused for verified-domain addresses under `sso_mode = required`.
- **Orgs.** A first login with no membership creates a personal org. Org routes answer only for the session's active org.
- **The `billing` org role is gone.** Migration 023 moves every membership that carried it to `member` with no workspace roles, revokes open invites for it, and rewrites IdP group rules that mapped to it to `member` with no workspace roles (rule order kept). A member with no workspace role is refused by every route that asks for a role, and is answered by routes that ask only for a session. The old role was held to `/api/auth/*`, `/api/orgs/*` and `/api/status`, so review these members after the upgrade: give them a workspace role or remove them.
- **Ingest.** The webhook and OTLP receivers refuse a call without a token. `AGD_OPEN_INGEST` has no effect in this mode.

## Tenancy

- Workspaces belong to an org (`workspaces` table). A session lists and selects only its active org's workspaces; a `member` only the ones on its membership. Anything else answers `400 Unknown workspace`.
- A route whose `instance_id` path parameter names another org's instance answers 404.
- WebSocket delivery rechecks session validity, active organization and workspace membership against a session read at most 5 seconds ago. A revoked session, a removed membership or a narrowed role or grant can still receive events for up to 5 seconds; the socket is closed within 30 seconds. HTTP requests have no such window: they read the session on every request. Instance events go only to sessions authorized for that target; an event that names an instance and no org belongs to that instance's org. An event that names neither is an installation event and goes to installation administrators only. The full rule is in [architecture.md](architecture.md#request-lifecycle).
- Not tenant-scoped: secret resolution, module installs, the Harness vault, Docker hosts and clusters, and the encryption key. One install key encrypts every org's values. Do not treat `cloud` mode as a hard isolation boundary for those surfaces.

## Default for writes

Since 2026-11-24 every POST, PUT, PATCH and DELETE under `/api/` needs the operator role or higher, whether or not the route declares a role. The check is one app-level dependency (`backend/write_gate.py`), so a route added later is covered without asking for it. It runs before the route's own checks, which can only ask for more: admin and installation-administrator routes are unchanged.

- The role is the one the request already carries: the session's role on the requested workspace, the admin bearer, or the edge identity. In edge mode with `AGD_REQUIRE_AUTH` off every caller is an operator, as before. The check reads no database.
- The routes it does not apply to are in one list, `WRITE_OPT_OUT`, each with a one-line reason: the ingest endpoints (their token decides), sign-in and account recovery (no session yet), the caller's own account under `/api/auth`, creating and leaving an org, the agent bindings routes (an installation API key with the `admin` scope decides), and three writes that only change the caller's own view. [`api-reference.md`](api-reference.md) has the table.
- `/api/v1` and `/api/mcp-dashboard` are mounted sub-apps with their own check (API key scopes; the MCP token or an installation administrator). `MOUNTED_APPS` in the same file names them.
- Community-module routes have the same floor. The module middleware resolves the caller's role on the installation, refuses a write below operator, and the default reads that role.
- `tests/test_viewer_write_routes.py` signs in as a member whose only role is viewer and sends every write route. A route off the list must answer with the default's 403. A listed route must behave as the test's table says. The test also fails when the list names a route that no longer exists, when a route off the list has a path a listed pattern would match, and when a sub-app is mounted under `/api/` without being named.

## API keys and machine tokens

| Credential | Header | Storage | Notes |
|---|---|---|---|
| Public API key (`/api/v1/*`) | `X-API-Key` | `api_keys` table, SHA-256 only | Format `agd_<base64url>`, shown once. Scopes `read`, `trigger`, `write:instances`, `write:secrets`, `admin`. `trigger` satisfies `read`; `admin` satisfies all. A disabled or expired key stops verifying at once. |
| Per-org ingest token | `x-agd-webhook-token` or `x-agd-otel-token`, else Bearer | `ingest_tokens`, SHA-256 plus a 16-character prefix | Format `agdi_<kind>_<hex>`, kind `webhook` or `otel`, shown once. Stamps its org on what it ingests. |
| Install ingest tokens | Same headers | Environment: `AGD_WEBHOOK_TOKEN`, `AGD_OTEL_TOKEN` | Attribute to org `default`. Compared in constant time. |
| Dashboard MCP | Bearer | Environment: `DASHBOARD_MCP_TOKEN` | Opens `/api/mcp-dashboard`. Installation administrators also have access. |

## Ingest endpoints

- `POST /api/errors/webhook` and `POST /api/messages/webhook` go through `backend/webhook_guard.py`: 401 on a bad token, 429 over `AGD_INGEST_RATE` (default 600 per minute, 0 turns it off). A call that carries neither `AGD_WEBHOOK_TOKEN` nor a per-org token is refused with 401, in every mode, since 2026-11-24. `AGD_OPEN_INGEST=true` restores the open receiver in `edge` and `local` mode (never in `cloud`); the app then logs a startup warning. Without a token and without the opt-out the startup log says the webhooks refuse every call.
- `POST /api/otel/v1/traces` answers 404 unless `AGD_OTEL_ENABLED=true`. Then: token as above, `AGD_OTEL_INGEST_RATE` (default 600 per minute), body cap `AGD_OTEL_MAX_BODY_BYTES` (default 8 MiB). An enabled receiver without `AGD_OTEL_TOKEN` refuses every call that carries no per-org token, unless `AGD_OPEN_INGEST=true`. Either way the app logs a startup warning.
- The rate limiter (`backend/ratelimit.py`) is in-process and keyed on socket peer address plus token. It never reads `X-Forwarded-For`, so behind a reverse proxy all callers that share a token share one budget. Each replica keeps its own budget.

## CORS

`backend/auth/cors.py` allows the origin of `AGD_PUBLIC_URL` plus `AGD_CORS_EXTRA_ORIGINS` (comma-separated), with credentials. There is no wildcard in any mode since 2026-10-24. With neither variable set, only same-origin browser requests work. Server-to-server callers send no `Origin` and need no entry. The list is read at process start; the startup log prints `CORS origins: ...`. A change needs a restart.

`/ws` checks the `Origin` of the upgrade in every mode. It must be one of the origins above, the request's own `Host` (any scheme), or `X-Forwarded-Host` with `AGD_TRUST_FORWARDED_FOR=true`. Anything else closes with code 4403. A client that sends no `Origin` (a script, not a browser) passes this check and still needs an identity.

## Content-Security-Policy

Since 2026-11-24 every response carries a `Content-Security-Policy` built by `backend/csp.py`, plus `X-Frame-Options: DENY`. A response that sets its own policy keeps it (module static files and module worker responses send `sandbox`).

| Directive | App pages and API | `/login` |
|---|---|---|
| `default-src` | `'self'` | `'self'` |
| `script-src` | `'self' 'unsafe-inline'` | `'self'` |
| `style-src` | `'self' 'unsafe-inline'` | `'self' 'unsafe-inline'` |
| `img-src` | `'self' data:` | `'self'` |
| `font-src`, `connect-src` | `'self'` | `'self'` |
| `worker-src`, `frame-src` | `'self'` | `'none'` |
| `object-src` | `'none'` | `'none'` |
| `base-uri`, `form-action` | `'self'` | `'self'` |
| `frame-ancestors` | `'none'` | `'none'` |

What it allows:

- Scripts, styles, fonts, images, web workers, XHR, server-sent events and the WebSocket from the app's own origin. `'self'` covers `ws:` and `wss:` to the same host in current Chrome, Firefox and Safari. An old browser that reads `'self'` as http and https only refuses the WebSocket, and live updates stop.
- Inline scripts and inline event handlers on app pages. The views carry about 140 inline event-handler attributes (`onclick=` and the like), and `index.html` has two inline scripts (the sidebar restore and the import map). `'unsafe-inline'` stays until the handlers move into the modules, so the policy does not stop an injected inline handler. It does stop a script, style, font or request from another host.
- Inline styles on every page. The views and both editors set `style` attributes.
- `data:` images on app pages, which Monaco uses for its markers.

What it does not allow:

- Any other host. No page loads a script, style, font or image from a CDN, and the browser sends no request to one. An image in rendered Markdown that points at another host does not load.
- `eval` and `new Function` (`'unsafe-eval'` is absent). CodeMirror and marked do not use them. Monaco's loader tries `new Function` once in each web worker and falls back to `importScripts` when it is refused, so a worker may log one refused-eval message in the console and works.
- `blob:` and `data:` scripts and workers. Monaco's workers start from `/vendor/monaco/vs/base/worker/workerMain.js`.
- Being framed, plugins (`object-src 'none'`), and a `<base>` or form target on another origin.

Settings:

| Variable | Default | Effect |
|---|---|---|
| `AGD_CSP_REPORT_ONLY` | `true` | `true` sends the policy as `Content-Security-Policy-Report-Only` and keeps only `frame-ancestors 'none'` enforced. The browser then logs what the policy would block and blocks nothing. There is no report endpoint; read the browser console. `false` enforces the policy. Report-only is the default for the first release that carries the policy; the release after it enforces by default |
| `AGD_POSTHOG_KEY` | empty | With a key set, `script-src` and `connect-src` on app pages also list the PostHog host. Never on `/login`. No page loads PostHog today; the setting exists so the policy and browser analytics switch on together |
| `AGD_POSTHOG_HOST` | empty | The PostHog origin, `https://host` with an optional port. Empty is `https://us.i.posthog.com`. For the two PostHog Cloud regions the matching `-assets` host is added. A value that is not an https origin is ignored |

Not covered:

- `/docs`, `/redoc`, `/api/v1/docs` and `/api/v1/redoc` send `frame-ancestors 'none'` only. FastAPI's Swagger UI and ReDoc pages load their script and style from `cdn.jsdelivr.net` (ReDoc also a Google font), so the policy would break them. Those four pages are the only ones that load code from another host. They do not work on an install with no internet.
- A community module's frame is a `srcdoc` document, so it inherits the app's policy. A module that loaded a script, style, font or image from another host, or called another host with `fetch`, no longer can. It ships its assets under `static/` and reaches the network through its backend. See [`modules/README.md`](../modules/README.md).

### Browser libraries

The browser gets marked (Markdown), CodeMirror 6 (the Harness editor) and Monaco (Code Lab) from `/vendor/`, which is `frontend/vendor/` in the image. Before 2026-11-24 they came from esm.sh without a version and from jsDelivr.

- `frontend/vendor/versions.json` pins each package with its version and the tarball hash from the npm lockfile. `frontend/vendor/README.md` lists package, version and licence; the licence files are in `frontend/vendor/licenses/`.
- `frontend/index.html` carries an import map that resolves the module names (`marked`, `codemirror`, `@codemirror/state`, ...) to those files. `frontend/vendor/importmap.json` is the checked copy. Import maps need Chrome 89, Firefox 108 or Safari 16.4.
- `/vendor/` is open before sign-in, like `/js/` and `/css/`: the login gate covers `/api/` only, and the folder holds public library files and nothing of the install.
- `node scripts/vendor-browser-libs.mjs --check` compares the tree with the pinned packages. To upgrade, change a version in `versions.json`, run the script with `--update`, and review the new hash in the diff. The script installs with `npm install --ignore-scripts` and refuses a tarball whose hash differs from the pin.
- `tests/test_vendor_assets.py` fails when a file under `frontend/` or `modules/*/static/` names a remote script or stylesheet host.

## Encryption at rest

| Data | Where | Protection |
|---|---|---|
| n8n instance API keys | Postgres `secret_store` as `$N8N_KEY_<name>`; an inline key on an instance record is moved there at boot | Fernet |
| Stored n8n owner passwords | Postgres `n8n_instances`, inside the instance record | Fernet, `fernet:` prefix |
| Secret store values (`$NAME`, `$NAME.field`) | Postgres `secret_store` | Fernet, per value |
| OIDC client secrets, SAML SP keys | Postgres `secret_store` | Fernet |
| MCP server tokens, assistant provider keys pasted as values | Postgres `mcp_servers`, `assistant_settings` | Fernet, `fernet:` prefix |
| TOTP secrets | `users.mfa_secret_enc` (Postgres) | Fernet |
| Passwords, recovery codes | Postgres | Argon2id hashes |
| Sessions, single-use tokens, API keys, ingest tokens | Postgres | SHA-256 of the value |
| Everything else in Postgres (errors, events, spans, module installs) | `DATABASE_URL` | Not encrypted by the app |
| `secret_scopes`, `docker_hosts`, `k8s_clusters`, `module_endpoints`, `credential_mirrors` | Postgres | Not encrypted; they hold names and `$refs`, no values |
| `secrets.json.imported-<date>`, `config.json.imported-<date>` | `data/`, left by the import of 2026-11-24 | The values as they were on that day, Fernet-encrypted. Not read. Remove them once a newer database dump exists |

## Key management

One key encrypts everything in the table above that says Fernet. `backend/config.py` resolves it in this order: the `SECRET_KEY` environment variable, then `data/.secret_key`, then a new random key written to `data/.secret_key` (mode 600) with a startup warning. The Fernet key is the SHA-256 of that string.

The file key sits in the same volume as the values it encrypts, so reading that volume is enough to decrypt them. Since 2026-11-24 (`backend/startup_checks.py`):

- `cloud` mode (unsupported, see Cloud mode) refuses to start without `SECRET_KEY` in the environment. The process exits before it opens the database.
- `edge` and `local` mode start and log `SECRET_KEY IS NOT SET IN THE ENVIRONMENT` on every boot while the file key is in use.
- To move an install off the file key, set `SECRET_KEY` to the content of `data/.secret_key`, restart, check that stored values still decrypt, then remove the file. A different value makes every stored value unreadable.

- Both deploy packages and `deploy/local-podman` set `SECRET_KEY` from the environment (`AGD_SECRET_KEY`), so no `.secret_key` file exists there. The dashboard-only compose uses the file unless `.env` sets `SECRET_KEY`.
- Losing the key makes every encrypted value unrecoverable, including TOTP secrets. Back it up with the data. See [backup-restore.md](backup-restore.md).
- There is no rotation command. Changing the key without re-encrypting breaks every stored value.
- Values with the legacy `enc:` prefix still decrypt and log a migration warning. That format is unauthenticated.

## Secret references

A config value that starts with `$` is a reference. `_resolve_secret_ref` checks `os.environ` first, then the secret store (Postgres `secret_store`). `$NAME.field` reads one field of a compound secret.

The `secret_scopes` table restricts which n8n instances a secret is mirrored to. Only the credential mirror reads it. It is not a general access boundary: any code path that resolves `$NAME` ignores it.

One route returns a resolved reference to the browser: `GET /api/n8n/instances/{id}/login`, the address behind "Sign in to n8n". Its limits:

- Only an installation administrator can store a `$NAME` reference as an instance's URL or login URL.
- The caller must be able to see the instance. Anyone else gets 404 and nothing is resolved.
- The answer is the scheme, host, port and path. A username, password, query string or fragment in the stored value is dropped.
- A value that is not an `http` or `https` URL is a 404 that does not repeat the value or the reference name.

So a reference bound as an instance address is readable, as an address, by every user who can see that instance. Do not bind a secret there that is not the instance's address.

Who may name a stored secret in a request: an installation administrator only. Every route that takes a reference from a request and later resolves it calls `authorize_secret_references` (`backend/roles.py`) first and answers `403 Installation administrator required` to anyone else. A new route that resolves a reference has to call it too. The routes, since 2026-11-25:

- An n8n instance: URL, login URL, API key, owner password, and the references in its topology (since 2026-11-24).
- An LLM Cost source (`POST` and `PUT /api/llm-cost/sources`). Every source type that takes a credential takes it as a reference, so adding one is an installation administrator's job. On a source that carries a reference, any change to its options needs one too, because the URL decides where the secret is sent. Name, colour, interval and the enabled switch stay with an operator.
- The LLM Cost MQTT bridge (`PUT /api/llm-cost/settings`): any change to the `mqtt` block while it carries `username_ref` or `password_ref`.
- An n8n External Secrets connection (`POST /api/n8n/secret-providers/instances/{id}`): a setting whose value is a reference. A typed value is the operator's own to send.
- The n8n OIDC client secret (`PUT /api/n8n/identity/instances/{id}/oidc`): a reference. A typed secret stays with the workspace admin.

The Redis password of a queue-mode instance (`redis.password_ref` in its topology) is sent to the topology's own Redis. With a Redis host override (`queue.redis_host`) it is sent only when an installation administrator saved that host and port; an operator's override is sampled without the password, and the Workers diagnosis says so. Changing the host or port drops the approval.

A reference stored before 2026-11-25 is not checked again: an LLM Cost source or MQTT login an operator saved earlier keeps resolving until it is edited or removed. Review `GET /api/llm-cost/sources` and the MQTT settings after the upgrade.

## Infisical hydration

At boot `backend/main.py` calls `infisical_client.hydrate_env()` once, for the configured path (`INFISICAL_PATH`, default `/`). Values go into `os.environ`, never into the secret store. A name already set in the environment wins over the vault value. Hydration is skipped when Infisical is not configured or unreachable and never fails startup.

| Variable | Purpose |
|---|---|
| `INFISICAL_HOST` | Base URL. Required: without it the Infisical integration reports as not configured |
| `INFISICAL_MACHINE_IDENTITY_CLIENT_ID`, `INFISICAL_MACHINE_IDENTITY_CLIENT_SECRET` | Universal-auth machine identity |
| `INFISICAL_TOKEN` | Static bearer; used instead of the machine identity when set |
| `INFISICAL_PROJECT_ID` | Project id |
| `INFISICAL_ENV` | Environment slug, default `prod` |
| `INFISICAL_PATH` | Path for the first call, default `/` |

## Outbound calls

- **TLS.** `AGD_TLS_VERIFY` (default `true`) controls certificate verification for outbound HTTPS. `false`, `0`, `no` or `off` disables it for the whole process. A `tls_verify` field on an instance record overrides it for public-API calls to that instance (`backend/net.py`). The owner-session transport (`backend/n8n_session.py`) reads only the global switch.
- **Secret references and the environment.** A bare `$NAME` resolves from the environment first, then from the secrets store, so provider keys can come from `.env` or the Infisical hydrate. The app's own configuration never resolves that way: every `Settings` field, `SECRET_KEY`, `DATABASE_URL`, the libpq variables, and any name starting `AGD_`, `POSTGRES_`, `INFISICAL_`, `AWS_`, `KUBERNETES_`, `DOCKER_` or `SSH_`. A secret stored under such a name in the secrets store still resolves, and `AGD_SECRET_ENV_ALLOW` re-allows a name. This does not decide who may attach a secret to an instance or an MCP server, and secret scopes are still checked by the n8n credential mirror only.
- **SSRF guard.** One rule in `backend/net.py` decides which addresses the server may dial for a URL a user supplied. It refuses link-local (including the cloud metadata address `169.254.169.254`), multicast, reserved and unspecified targets, and since 2026-11-25 the metadata addresses that sit outside link-local space, in every mode and whatever the allowlist holds: `fd00:ec2::254` (AWS over IPv6), `100.100.100.200` (Alibaba), `192.0.0.192` (Oracle) and `168.63.129.16` (Azure WireServer). Loopback and private ranges are allowed, because self-hosted n8n, Ollama and Qdrant live there. `AGD_EGRESS_ALLOW_CIDRS` narrows that to listed ranges. In cloud mode the rule is stricter for the calls below: only public addresses, or ranges listed in `AGD_EGRESS_ALLOW_CIDRS`, are dialed.
  - Since 2026-11-24 every call to an n8n instance URL, an MCP server URL, the Ollama URL and a Qdrant URL (assistant RAG and knowledge sources) goes through `net.guarded_client`. It resolves the name, checks every address and dials the address it checked, so a DNS answer that changes between the check and the connection (rebinding) has no effect. Each redirect hop is checked the same way. A refused target shows as a connection error that names the address.
  - Since 2026-11-25 the LLM Cost providers and the alerts webhook delivery go through `net.guarded_client` as well, and the queue Redis probe resolves, checks and dials the same way (`backend/modules/queues/redis_probe.py`).
  - The errors router, the Ollama connection test and Observe trace forwarding (`AGD_OTEL_FORWARD_URL`, on every send) run `assert_safe_probe_url` on the URL before the call. That check does not pin the address.
  - When the process has an outbound proxy in its environment (`HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`), the proxy does the dialing. The app then checks the name when it resolves locally and cannot pin the address.
  - Not covered: Slack and Discord webhook URLs (alerts and notifications), MCP calls made by subprocess agents (`backend/modules/agents/runtime`), and the module HTTP bridge, which has its own pinned endpoints.
- **Identity provider URLs.** Every request to an OIDC or SAML provider is checked before it is sent, including the JWKS, token and userinfo endpoints a discovery document names and each redirect of a metadata URL. In cloud mode the URL comes from a tenant, so it must be https and resolve only to public addresses (`assert_public_url`); list a private provider's subnet in `AGD_EGRESS_ALLOW_CIDRS`. In local mode the permissive guard above applies, with one difference (`assert_idp_url`): `AGD_EGRESS_ALLOW_CIDRS` adds to the public internet for these calls and does not replace it. A public provider (Entra ID, Okta, Google) passes whatever the list holds; a provider on a private address needs its range in the list once the list is set; loopback passes; link-local, multicast and reserved addresses never do. Until 2026-11-24 a set list refused every public provider in local mode.
- **n8n owner session.** Where an instance stores an owner login, the app signs in at `/rest/login` and keeps the cookie in memory. Writes to `/rest/workflows`, `/rest/credentials` and `/rest/executions` are refused on that transport.
- **Non-essential calls.** A fresh install calls `openrouter.ai` (price list, at boot and when the cached list is older than `AGD_PRICEBOOK_REFRESH_HOURS`), `deprecations.info` and `endoflife.date` (model lifecycle feeds, daily) and `api.pwnedpasswords.com` (first five characters of a password's SHA-1, on owner setup and password changes). No user data is sent. `AGD_OFFLINE=true` stops all three. Each also has its own switch: `AGD_PRICEBOOK_DISABLE_REFRESH=1`, `AGD_LIFECYCLE_DISABLE_FETCH=1`, `AGD_HIBP_CHECK=false`. Offline, prices come from the bundled table and the last downloaded list, the Models tab uses the last downloaded feeds and your overrides, and new passwords are not checked against known breaches.
- **Trace forwarding.** Off by default. With `AGD_OTEL_FORWARD_URL` set, every OTLP payload the Observe receiver accepts is also sent to that endpoint, for every org on the installation. Header values come from `$SECRET` references only. See `observe-and-reliability.md`.
- **The browser.** The app's pages load nothing from another host since 2026-11-24, and the Content-Security-Policy blocks it (see above). The exception is the four API documentation pages (`/docs`, `/redoc`, `/api/v1/docs`, `/api/v1/redoc`), which load Swagger UI and ReDoc from `cdn.jsdelivr.net`.
- **Deployed n8n instances.** n8n reports diagnostics to `telemetry.n8n.io` and checks for new versions by default. Docker bundles and Helm releases deployed from n8n Agency set `N8N_DIAGNOSTICS_ENABLED=false` and `N8N_VERSION_NOTIFICATIONS_ENABLED=false`. `AGD_N8N_TELEMETRY=true` on n8n Agency leaves both at n8n's defaults. An n8n connected by URL keeps its own settings.
- **Minted n8n keys.** `backend/n8n_keys.py` mints a scoped n8n API key over the owner session, limited to the scopes the instance offers. The raw key is stored encrypted and never returned or logged.

## Adoption and upgrade notes

- Before upgrading an SSO-only installation, confirm a working installation recovery credential and password sign-in for a break-glass owner. Tenant OIDC providers require client-secret re-entry, and tenant SSO requires a verified email domain. Migration 024 revokes previous tenant SSO sessions, outstanding invites and pending verification and recovery links. Send fresh links after the upgrade.
- The instance sign-in button opens n8n for the user’s own account. Rotate previously shared owner passwords and any database, service, or provider credentials exposed through inspection or logs. Where third-party code previously ran in the dashboard process, review installed modules and issued credentials before relying on the new boundary.
- The global backup scheduler, offsite settings, Vault policy, container and cluster operations, and unscoped agent history require installation administration. Users can manage workflow snapshots for instances on which they have operator access. Promotion needs operator on the target instance's workspace and viewer on the source's; creating target credentials from stored secrets needs an operator of the installation's organization and honours each secret's instance scope. An instance's placement (`runtime`, `deploy_ref`) and any secret reference in its topology require an installation administrator. Live account sessions receive only events with an authorized audience.

## Modules and agents

- Community modules require local or cloud authentication. Edge deployments cannot authenticate direct worker connections using reverse-proxy headers. Stop existing module workers before switching a running deployment to edge mode. Module installation, removal, endpoint configuration and isolation settings require an installation administrator. Module routes and the module list are open to the installation's own organization only: a session in another organization gets 403, whatever role it holds there.
- Community modules default to `container` isolation and require a working Docker socket, which is the opt-in overlay described under Docker socket below. Without it an installed module is marked failed at start and the rest of the app runs. Explicit `in_process` and `subprocess` settings are suitable only for fully trusted code. In container mode the host bridge owns credential injection for declared HTTP endpoints.
- `AGD_AGENTS_ENABLED=false` switches the agent routes off on the server since 2026-11-24, not only in the UI: `/api/agents/builder/*` (templates, files, assist), `POST /api/langgraph/agents`, `GET /api/langgraph/agents/{id}/graph`, `POST /api/langgraph/triage`, `POST /api/langgraph/runs/{id}/resume` and `POST /api/v1/agents/{id}/runs` answer 404 `agents_disabled`. Unset, the switch follows the `langgraph` extra: an image without it has these routes off. With the switch on they need an installation administrator.
- Code Lab's direct Python run endpoint returns HTTP 410. Installation administrators can review and register fleet agents into `data/registered-fleet-agents`. Registered code executes with dashboard privileges. Existing `data/workspace/agents` drafts require administrator review and re-registration.
- A community module's frame reaches the host API only through the page bridge, and the bridge forwards only that module's own namespace: `/api/<module-id>` and paths under it, the methods GET, HEAD, POST, PUT, PATCH and DELETE, and the headers `Accept` and `Content-Type` (`hostFetch` in `frontend/js/community-modules.js`). A module shown to an administrator cannot call `/api/admin/*` through it.
- The manifest's `frontend.nav.label` is validated on the server since 2026-11-24: plain text, 1 to 40 characters, no `<` or `>`, no control characters (`NavEntry` in `backend/module_registry.py`). A manifest that breaks the rule is refused at install and not loaded at start.
- Every `/api/<module>/*` request passes the `community_module_identity` middleware: client-supplied `X-AGD-*` headers are stripped, the manifest's `routes[].min_role` applies (mutating methods never below operator) and the trusted identity is injected. The app-wide default for writes reads the role this middleware resolved, so the two cannot disagree.
- Bundled modules install through the same scan and consent as a download. `AGD_BUNDLED_AUTO_INSTALL` skips the modal; a CRITICAL finding still refuses the install. Contract: [`modules/README.md`](../modules/README.md).
- Installation administrators manage shared assistant settings, MCP servers, knowledge files and the Harness notes vault. Scoped chat uses the configured model and the caller’s authorized instance. The assistant does not execute a state-changing tool during a chat turn. It returns a proposal that only `POST /api/assistant/tools/confirm` from an operator runs. `AGD_ASSISTANT_AUTORUN=true` removes that gate. `AGD_ASSISTANT_CONFIRM_MCP=false` removes it for MCP tools only.

## Container user

- The image runs as user `agd`, uid and gid 10001, since 2026-11-24. The code under `/app` belongs to root and the process cannot change it. `/app/data` and the process's own home are the paths it can write.
- The pod in `deploy/enterprise-stack-k8s` sets `runAsNonRoot`, drops every capability and forbids privilege escalation. The compose files set the user and nothing more.
- With the engine socket mounted this is not a boundary against the host. Whoever can open the socket controls the engine, and the compose files give the app user the socket's group so the Containers view works. The gain is inside the container: no write to the code, no privileged port, no root-only file.
- Subprocesses run as the same user: module workers in `subprocess` isolation, the two built-in subprocess agents (`health-check`, `error-analyzer`), `helm`, `kubectl`, `aws` and `ssh`. A subprocess of the same user can read the parent's `/proc/<pid>/environ` and the data volume, key file included. Running the image as uid 10001 does not change that; it only means such a process is no longer root.
- `AGD_UID=0` and `AGD_GID=0` put a compose install back on root. [`upgrading.md`](upgrading.md) has the one-time step for a data volume an older image wrote.

## Infrastructure credentials

- **Managed n8n bundles.** The encryption key, private Postgres password and runners token of each bundle are in the secret store as `$N8N_<INSTANCE>_ENCRYPTION_KEY`, `$N8N_<INSTANCE>_DB_PASSWORD` and `$N8N_<INSTANCE>_RUNNERS_TOKEN`. Deploy requests and stored snapshots carry only the references.
- **Remote Docker hosts.** A `docker_hosts` row holds an address and `$refs`. Key material is written to a mode-600 file in a 0700 temp directory only while a tunnel or client is open. SSH pins host keys in `data/ssh_known_hosts`.
- **Kubernetes.** A `k8s_clusters` row holds no credentials. For each helm or kubectl call the kubeconfig is written to a mode-600 temp file and the subprocess environment is scrubbed. Rendered values files under `data/k8s/` are secret-free.
- **Published ports of deployed containers.** Every template binds its host ports to `127.0.0.1` unless the deploy sets **Bind address** to `0.0.0.0` (field `bind`), since 2026-11-24. Before, a deployed n8n, database or model server listened on every interface of the Docker host. A community template that names no `HostIp` gets the same default. A bundle deployed before that date keeps `0.0.0.0` when it is recreated.
- **Container writes.** Start, stop, restart, pause, recreate and destroy need an installation administrator and, since 2026-11-24, act only on containers that carry an `ageniusdesk.*` label, which every container deployed from a template has (`AGD_CONTAINERS_SCOPE`, default `managed`). Any other container on the host (the app's own stack, a compose project of yours) answers 403; list, inspect and logs still work for it. `AGD_CONTAINERS_SCOPE=all` opens the writes to every container of the host. Every container write leaves an audit line: `docker.container.action`, `docker.container.recreate`, `docker.container.destroyed`, `docker.bundle.recreate`, `docker.bundle.destroyed`, `docker.deploy.started` (field names only, no values) and `docker.container.refused`.
- **Community templates.** A template in `data/templates/*.json` is filled on parsed JSON: a field value lands inside one string and cannot add keys such as `Privileged` or a bind mount. A `number` field must be a whole number and every published host port must be 1 to 65535. The template file itself is trusted: it can ask for anything Docker allows.
- **Docker socket.** No base compose file mounts the Docker (or Podman) socket into the app container since 2026-11-24. The mount is an overlay beside each file: `docker-compose.docker-socket.yml` for `docker-compose.yml` and `docker-compose.test.yml`, and `compose.docker-socket.yaml` in `deploy/enterprise-stack` and `deploy/local-podman`. For `docker-compose.yml` and `docker-compose.test.yml` the overlay is opt-in. The two `deploy/` packages run with it by default, through `COMPOSE_FILE` in their `.env`, because n8n Agency reads their n8n from its containers; `COMPOSE_FILE=compose.yaml` switches it off. The Helm chart never mounted one. With the socket the app can create, start, stop and remove every container on the host, which is root on that host; add the overlay only where that is accepted. Container and cluster management require an installation administrator. Docker inspection returns selected operational fields. Without the socket nothing fails at start: the Containers view reads "Docker is not connected", `/api/containers` reads answer 503 and `/api/containers/status` answers `reachable: false`, the setup wizard preselects "I already have n8n running", and for an instance that is read from its containers (a bundle or a compose project) the per-role health and worker lookups answer `ok: false` with the reason. Community modules in `container` isolation do not start. Remote Docker hosts registered under Settings > Targets connect over TCP or SSH and do not use the local socket.

## Audit log

`backend/audit.py` writes one line per privileged action to the Python logger `agd.audit` at WARNING: `EVENT actor=... org=... scope=... outcome=... {json}`. Point a log shipper at that logger name.

- Every field passes `scrub()`: keys containing `password`, `passwd`, `secret`, `token`, `api_key`, `apikey`, `authorization`, `auth`, `credential`, `private_key` or `session` are redacted; long strings are truncated; depth is capped.
- A logging failure never fails the request.
- `audit.record` writes to the process log only, not to Postgres. Retention is whatever the log pipeline keeps.

## Known gaps

- Edge headers are trusted without verification (see Edge mode). The shipped Caddy and Traefik configs strip client copies; any other proxy has to be set up to do so.
- The dashboard-only compose and the two local rigs run edge mode with the gate off (`AGD_ALLOW_OPEN_EDGE=true`). They publish on `127.0.0.1`. Setting `AGD_BIND_ADDR=0.0.0.0` without turning sign-in on exposes an open install.
- The Content-Security-Policy allows inline scripts and inline event handlers on app pages (`'unsafe-inline'`), so it does not stop an injected handler. It has no report endpoint.
- `/docs`, `/redoc`, `/api/v1/docs` and `/api/v1/redoc` load Swagger UI and ReDoc from `cdn.jsdelivr.net` with a major version only and no integrity hash, and are outside the policy. That script runs on the app's origin for a signed-in operator who opens one of those pages.
- `deploy/enterprise-stack` (Compose) publishes n8n and Infisical before `stack-bootstrap` has created their first accounts. Since 2026-11-24 the shipped Caddyfile answers 403 on the calls that create them, so the window is closed at the proxy and nowhere else: a different proxy in front of the stack has to refuse `/rest/owner/setup*`, `/api/v1/admin/signup*` and `/api/v1/admin/bootstrap*` itself. `deploy/enterprise-stack-k8s` has no such rule: its ingress publishes `vault.<domain>` before the bootstrap Job runs, and the n8n ingress comes from the n8n chart. Keep the cluster's ingress unreachable from untrusted networks until the Job has finished.
- No key rotation.
- Login and ingest rate limits are per process and in memory.
- Tenancy does not cover secrets, modules, the vault, Docker hosts, clusters or the encryption key.
- In `edge` and `local` mode the encryption key may still be the file `data/.secret_key` next to the ciphertext. The app warns and starts.
- The audit trail is log-only.
- `deploy/enterprise-stack`, `deploy/enterprise-stack-k8s` and `deploy/local-podman` set `AGD_OPEN_INGEST=true`, so their error and message webhooks accept a call without a token. The error handler the app installs on n8n reads its token from n8n's environment (`$env.AGD_WEBHOOK_TOKEN`) and the packages do not set one there. Their OTLP receivers carry a token.
- Read routes have no app-wide default: a GET with no role dependency has the identity gate as its only check. Writes do, see "Default for writes" above. `tests/test_viewer_write_routes.py` walks the writes only.
- No container sandbox for agent code. A registered fleet agent is imported into the app process, and the subprocess agents run as the app's own user with its data volume and its environment readable. Separating them needs a second user or a container per run; neither exists. Code Lab's direct run of editor code is retired (410).
- With the gate on (edge mode) or in `local` and `cloud` mode, the built-in agent examples that read the app's own API over `http://localhost:3000` with no credential (`backend/modules/agents/workflows/health_check`, `error_analyzer`, the Agent Builder `tools` template) get 401.
- In `cloud` mode the Secrets view, the credential mirror and the dashboard MCP endpoint answer 403 or 401 for every organization except `default`: the secret store, the Infisical identity and the MCP tools are install-wide and have no per-organization scope.
- The mirror's `env` and `path` for an Infisical source are not limited to the configured `INFISICAL_ENV` and `INFISICAL_PATH`.

## Reporting a vulnerability

Report privately to the maintainers. Do not open a public issue.
