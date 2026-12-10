Last updated: 2026-11-24

# Troubleshooting

Each entry gives the symptom, the cause, then the fix. Commands use the dashboard-only compose (`docker-compose.yml`, service `dashboard`). In `deploy/enterprise-stack` the service is `agd`; in `deploy/local-podman` use `podman compose` and service `agd`.

## Startup and database

### The app container never becomes healthy, or restarts in a loop

n8n Agency is PostgreSQL only. Check the database first.

- **Wrong `DATABASE_URL`.** `docker compose logs dashboard` shows a connection error. In the dashboard-only compose the default is built from `POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB` (`agd` / required / `agd`).
- **Postgres is not healthy.** `dashboard` waits for `postgres` to pass its health check.

  ```bash
  docker compose logs postgres
  docker compose exec postgres pg_isready -U agd -d agd
  ```

- **A migration failed.** `run_migrations()` (`backend/db.py`) applies each file in `backend/migrations/` in one transaction and records it in `schema_migrations`. A failure logs `migration NNN_name FAILED` and stops startup; nothing from that file is applied. List what landed:

  ```bash
  docker compose exec postgres psql -U agd -d agd -c "SELECT version, name FROM schema_migrations ORDER BY version;"
  ```

### The app exits at start with `state store start-up failed, refusing to start`

Since 2026-11-24 instances, secrets and settings are rows in Postgres, and the JSON files under `data/` are imported once at boot. The traceback under the message names the cause.

- **A JSON file is not readable** (`config.json`, `secrets.json`, `secret_scope.json`, `docker_hosts.json`, `clusters.json`, `module-endpoints.json`, `credential_mirrors.json`): truncated, not JSON, or not readable by the container user. Nothing was imported from that file and it was left in place. Repair it, or restore it from the data volume backup, and start again. To start without it, move it out of `data/`; its records are then not imported.
- **The state store could not reach Postgres**, although the migrations ran: the database went away in between. Start again.

`GET /readyz` lists `state_store` under `failed` for as long as the process lives.

### `<file> exists but <tables> already holds rows; the file is not read` in the log

A JSON state file sits in `data/` next to tables that already hold its records, for example after a data volume restore from before 2026-11-24 onto a current database, or because a script wrote `config.json`. The database is the record; the file is ignored on every boot and the warning repeats. Rename or remove the file. To add an instance or a secret, use the UI or the API, not the file. See [backup-restore.md](backup-restore.md).

### An instance or a secret added on one replica is missing on another for a moment

Each replica reads state from memory and checks Postgres for changes at most every `AGD_STATE_SYNC_SEC` seconds (default 2). A longer gap with `state store version check failed, serving cached rows` in the log means that replica could not reach Postgres; it retries after 30 seconds and catches up on the first check that succeeds.

### `auth bootstrap: <step> failed` in the log

One of the boot imports failed (workspaces, `users.json`, `api_keys.json`, edge admins). Each step is independent and logged; the app still starts. Fix the cause named in the traceback and restart. The steps are idempotent.

### `auth bootstrap: users.json entry '<name>' has no email`

A legacy user whose username is not an email address was imported without one. It cannot sign in under `local` mode until it has an address.

## Sign-in

### Every account call answers `409 auth_mode_edge`

The install runs in `edge` mode, which has no accounts. `/api/auth/login`, `/api/auth/setup`, `/api/auth/me` and the SSO start routes all answer this way. Set `AGD_AUTH_MODE=local` and restart to use the login page. The startup log prints `auth mode: <mode>`.

### `AGD_AUTH_MODE` is set but the app still runs as edge

The value is not `edge`, `local` or `cloud`. The log shows `AGD_AUTH_MODE='<value>' is not one of edge/local/cloud; running as edge`.

### API calls answer `401 login_required`

`local` or `cloud` mode, and the request has no live session. Sign in at `/login`, or send `Authorization: Bearer <AGD_ADMIN_TOKEN>` from a script. Edge headers are ignored in these modes.

### API calls answer `401 Authentication required`

`edge` mode with `AGD_REQUIRE_AUTH=true`, and the request carries neither `Cf-Access-Authenticated-User-Email`, `X-Forwarded-User`, nor the `AGD_ADMIN_TOKEN` bearer. Check that the proxy injects the header, or send the bearer.

### A POST from the browser answers `403 csrf_origin_mismatch`

The request's `Origin` does not match an allowed origin. Set `AGD_PUBLIC_URL` to the URL users type. Or make the proxy forward `X-Forwarded-Host` and `X-Forwarded-Proto` and set `AGD_TRUST_FORWARDED_FOR=true`; without that setting the two headers are ignored (since 2026-11-24). Restart after changing either.

### Live updates stop and `/ws` closes with code 4403

The upgrade's `Origin` is not the app's own. This happens behind a proxy that rewrites `Host`. Set `AGD_PUBLIC_URL` to the URL users type, or keep the original `Host` at the proxy.

### The session cookie is not kept after login

The cookie is `Secure` only when `AGD_PUBLIC_URL` starts with `https://`. If the app is served over https but `AGD_PUBLIC_URL` is unset or http, the cookie name and flags do not match the deployment. Set `AGD_PUBLIC_URL` to the https URL.

### Login keeps answering `invalid_credentials` with the right password

Five failures in 15 minutes lock the account for 15 minutes, longer on repeats (up to 4 hours). The response does not say so. Wait, or reset the password.

### Every route answers `403 mfa_enrollment_required`

The org requires MFA and this password session has no factor. Enroll under Settings, Account; `/api/auth/*` stays reachable for that.

### Password login answers `403 sso_required`

The org's `sso_mode` is `required` and the address is on one of its verified domains. Sign in through the IdP. Owners can still use a password while `sso_breakglass_owners` is on.

### A cross-origin frontend gets CORS errors

There is no wildcard origin. Add the origin to `AGD_CORS_EXTRA_ORIGINS` (comma-separated, with scheme) and restart. The startup log prints `CORS origins: ...`; an entry without scheme and host is logged as ignored.

## Instances

### Adding an n8n instance fails the connection test

The app calls `GET {url}/api/v1/workflows?limit=1` with the API key. The message names the class: `dns`, `auth` (n8n answered 401, create a new key), `notfound`, `timeout`.

- Self-signed certificate: set `AGD_TLS_VERIFY=false` (whole process), or use a trusted certificate.
- The URL must be reachable from inside the app container, not from your browser.

### A route with an instance id answers 404 although the instance exists

The instance belongs to another org, or is outside the selected workspace. Switch workspace, or check which org owns it.

### `400 Unknown workspace '<id>'`

The workspace id in `?workspace=` or `X-AGD-Workspace` does not exist in the session's org, or the member has no role on it.

### A shared link opens in another workspace, or on another instance

A view URL carries the workspace as `?ws=<id>` (`ws=all` is all workspaces). The link opens in that workspace when you can see it. When you cannot (another org's workspace, one you have no role on, a deleted one) the app keeps your current workspace and rewrites `ws` in the address bar.

The active instance is not in the link. You see your own: the one you last picked in this browser session, or the installation default. If it is outside the link's workspace, or was removed, the app uses the first instance you can see in that workspace. The instance switcher reads "None in this workspace" only when the workspace has no instance you can see.

### API keys, the dashboard MCP token or the error webhook use the wrong instance

With a login (`AGD_AUTH_MODE=local`) the instance switcher changes only your own browser session. Callers without a session use the installation default. Settings › Instances marks it "Installation default"; an installation administrator changes it with **Make default** on another row. An API key can also name the instance per call with the `X-AGD-Instance` header.

## Errors and ingest

### The Errors view is empty while workflows fail

1. The error-handler workflow in n8n must be active and set as the instance's error workflow.
2. Its HTTP Request node must post to this install's `/api/errors/webhook`.
3. The call must send a token as `x-agd-webhook-token` or a Bearer: `AGD_WEBHOOK_TOKEN`, or a per-org ingest token. A missing or wrong token answers `401 Invalid or missing webhook token`. Since 2026-11-24 this also holds when no `AGD_WEBHOOK_TOKEN` is set. The installed handler reads the token from `AGD_WEBHOOK_TOKEN` in n8n's environment. On a trusted network `AGD_OPEN_INGEST=true` accepts calls without one (not in `cloud` mode).
4. `429 Rate limit exceeded` means the caller passed `AGD_INGEST_RATE` per minute.

### n8n traces do not show under Observe

- `POST /api/otel/v1/traces` answers 404 with `OTel receiver disabled` unless `AGD_OTEL_ENABLED=true`.
- 401: the exporter does not send `AGD_OTEL_TOKEN` (Bearer or `x-agd-otel-token`) or a per-org `otel` ingest token.
- 413: the batch is larger than `AGD_OTEL_MAX_BODY_BYTES`.

### LLM Cost shows no data for an instance

The attributed figures come from traces. An instance that exports no traces (n8n Cloud cannot export OTLP) has none. Name it in `AGD_LLM_PULL_INSTANCES` (comma-separated instance names or ids) and restart; a scheduled pass then reads model usage from execution history every `AGD_LLM_PULL_INTERVAL_SEC` (default 300, floor 60), looking back `AGD_LLM_PULL_LOOKBACK_DAYS` (default 7). `GET /api/otel/pull/status` shows the last pass. A pass that reports `workflow list not readable` fetched nothing; check the instance's API key.

## Workers view

### A source shows as failed for a minute after the fault is fixed

A source (metrics, Redis or worker) that fails is not tried again for 60 seconds and reports its last failure in between, so one unreachable Redis cannot slow every tick. Wait 60 seconds or press Refresh, which tries all three. Diagnose on the instance card names the fix for each path.

### The Containers view says "Docker is not connected to this dashboard"

The app container has no engine socket. Since 2026-11-24 no base compose file mounts one. Start the stack with the overlay next to its compose file, for example `docker compose -f docker-compose.yml -f docker-compose.docker-socket.yml up -d`, and pass both files on every later command. In `deploy/enterprise-stack` and `deploy/local-podman` the overlay is `compose.docker-socket.yaml` and `.env` includes it with `COMPOSE_FILE=compose.yaml:compose.docker-socket.yaml`; a `.env` written before 2026-11-24 lacks that line. The same cause makes the per-role health and worker lookups fail (`docker lookup failed`) for an instance that is read from its containers, and stops community modules in `container` isolation.

### Workers and Redis read as unknown for a Docker bundle

The app container must be on the bundle's network (`agd-bundle-*-net`). It joins after a bundle deploy and again at boot. The join is refused when a container on that network uses the same name as the app's own `DATABASE_URL` host, because Docker DNS would then resolve the app's database name to the bundle's database. The deploy log says `Dashboard not joined to <network>: postgres on that network shadows the dashboard's own database host`. Point `DATABASE_URL` at a name the bundle does not use (the Postgres container name, as `deploy/local-podman` does) and recreate the app container.

## Browser

### The console names a Content Security Policy directive (`[Report Only] Refused to load ...` or `Refused to load ...`)

Since 2026-11-24 the policy allows scripts, styles, fonts and images from the app's own origin only ([security.md](security.md)). The message names what broke it. A script the app does not ship usually comes from a proxy in front of it (an analytics beacon, a "rocket loader") or from a community module's frame. With the default `AGD_CSP_REPORT_ONLY=true` the message starts with `[Report Only]` and nothing is blocked: remove the injection, then set `AGD_CSP_REPORT_ONLY=false` and restart to enforce. With enforcement on, the load is blocked; set the variable back to `true` to log without blocking. One message is expected and harmless: Monaco's web workers may log a refused `eval` once in Code Lab and carry on.

### Markdown shows as plain text, or the Harness editor or Code Lab stays empty

The libraries come from `/vendor/`. Open `/vendor/marked/marked.esm.js` in the browser: a 404 means the image was built without `frontend/vendor/`, or a proxy does not forward that path. `Failed to resolve module specifier "marked"` in the console means the page has no import map: the browser is older than Chrome 89, Firefox 108 or Safari 16.4, or a proxy serves a cached `index.html` from before the upgrade. In the YouTube Research module, update the installed copy in Settings > Modules.

## Modules

### A community module is refused with `Module requires app version >= X`

The installer compares the module's `min_app_version` with this build's module contract version, `tool.agency.module_api_version` in `pyproject.toml` (0.6.0), not with the product version. A module that needs a newer contract cannot install on this build. An installed module that fails the same check is listed with status `incompatible` and is not mounted.

### A bundled module in `AGD_BUNDLED_AUTO_INSTALL` did not install

The scan still runs at boot. A CRITICAL finding refuses the install and the outcome is written to the `agd.audit` log.

## Secrets

### The app exits at start with `Startup refused: Edge mode with AGD_REQUIRE_AUTH=false ...`

No sign-in is configured. Set `AGD_AUTH_MODE=local` for accounts, or `AGD_REQUIRE_AUTH=true` with `AGD_ADMIN_TOKEN` or an authenticating proxy. `AGD_ALLOW_OPEN_EDGE=true` starts the open install as before; use it only on a port nothing else can reach.

### An instance, MCP server, Ollama or Qdrant call fails with `Target address is not allowed` or `outside AGD_EGRESS_ALLOW_CIDRS`

The outbound guard refused the address the host name resolves to; the message names it. Link-local, multicast and reserved addresses are never dialed. With `AGD_EGRESS_ALLOW_CIDRS` set, every target outside loopback has to fall inside one of the listed ranges. In cloud mode loopback and private addresses need a listed range too.

Single sign-on is the exception: for calls to an OIDC or SAML provider the list adds to the public internet. A public provider needs no entry. If sign-in fails with `outside AGD_EGRESS_ALLOW_CIDRS`, the provider resolves to a private address: add its range.

### A container deployed from the Containers view does not answer from another machine

Templates publish on `127.0.0.1` since 2026-11-24. The deploy log says so when the instance URL names another host. Deploy again with **Bind address** `0.0.0.0`. On a Linux Docker host the dashboard container cannot reach a loopback port of the host either: use `0.0.0.0`, or register the instance by its container name on the bundle network.

### The app exits at start with `Startup refused: AGD_AUTH_MODE=cloud is not supported in this release`

Cloud mode (self-signup) is out of scope for now. Set `AGD_AUTH_MODE=local` for accounts and a sign-in page, or leave it unset for edge mode. `AGD_ALLOW_CLOUD_MODE=true` starts cloud mode anyway; it is unsupported and meant for development and tests.

### The app exits at start with `Startup refused: AGD_AUTH_MODE=cloud needs SECRET_KEY in the environment`

`cloud` mode does not run on the file key. Set `SECRET_KEY` to the content of `data/.secret_key` so existing values still decrypt, start the app, then remove the file.

### `fernet decrypt failed: SECRET_KEY does not match the one used to encrypt`

The key changed since the value was written: `SECRET_KEY` in the environment differs, or `data/.secret_key` was replaced or lost. Restore the original key. Without it the value must be entered again. See [security.md](security.md) and [backup-restore.md](backup-restore.md).

### `Generated new SECRET_KEY at data/.secret_key` after a restore

The restore did not bring back the key, so the app made a new one and nothing decrypts. Stop the app, restore `data/.secret_key` (or set `SECRET_KEY`), start again.

## WebSocket

### The live connection never comes up

- Behind a reverse proxy, WebSocket upgrades to `/ws` must be passed through.
- In `local` and `cloud` mode the socket closes with code 4401 when the upgrade carries no valid session cookie. Sign in again.

## Upgrading

### The app does not start after an upgrade

Read the log for `migration ... FAILED` first, then `CHANGELOG.md` for changes since your last pull. See [upgrading.md](upgrading.md).
