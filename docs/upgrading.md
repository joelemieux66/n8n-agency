Last updated: 2026-11-24

# Upgrading

How to move an n8n Agency install to a newer commit, and how to bump the n8n version in the deploy packages.

## Versions

- `pyproject.toml` has `version = "0.1.0"`. No release tag exists and `CHANGELOG.md` keeps everything under `[Unreleased]`, with dated entries. An upgrade is a move to a newer commit.
- `[tool.agency] module_api_version = "0.6.0"` is the community-module contract this build implements. The module installer checks a module's `min_app_version` against it, not against `version`. It changes only when the module runtime changes.
- Python floor is 3.11 (`requires-python`). The image is built on Python 3.12.

## Before you upgrade

1. Back up Postgres, the data volume and the encryption key. See [backup-restore.md](backup-restore.md).
2. Read `CHANGELOG.md` from the top down to the date of your last pull.
3. Check the settings that changed meaning, below.

## What runs at boot

Every start does the following, in this order. All of it is idempotent.

1. **Migrations.** `run_migrations()` (`backend/db.py`) applies every `NNN_name.sql` in `backend/migrations/` that is not in `schema_migrations`, in ascending order. Each file runs in one transaction with its bookkeeping row, so a failed file leaves nothing half applied. A failure logs `migration NNN_name FAILED` and stops startup. The set today is `000_baseline` through `031_template_projects`.
2. **State stores** (`backend/state_store.py`, since 2026-11-24). The stores are bound to Postgres. Then each of `config.json`, `secrets.json`, `secret_scope.json`, `docker_hosts.json`, `clusters.json`, `module-endpoints.json` and `credential_mirrors.json` that exists and whose tables are empty is imported in one transaction and renamed to `<name>.imported-<UTC date>`. A file whose tables already hold rows is not read and logs a warning. An unreadable file or a failed import stops startup with `state store start-up failed, refusing to start` and leaves the file in place. The log line `state imported from JSON files: ...` lists what was imported. A second boot finds no file and does nothing.
3. **Account bootstrap** (`backend/auth/bootstrap.py`). Each step is logged and independent; a failing step does not stop the others. When the default org, the workspace import, the user import, the API key import or the edge admin step has not finished, startup stops with `auth bootstrap steps did not finish: <steps>`. A failed signup purge does not stop it.
   - Org `default` exists.
   - Workspace entries that were in `config.json` (now the `workspaces` row of `app_settings`) are copied into the `workspaces` table under org `default`. This runs once; the setting `workspaces_imported` records it. On every boot, each org without a workspace gets one.
   - `data/users.json` entries become `users` rows with a password identity that carries the old PBKDF2 hash. The hash is replaced with Argon2id on that user's next login. An entry whose username is not an email address is imported without one and logs a warning.
   - `data/api_keys.json` entries become `api_keys` rows under org `default`, keyed by hash. The public API reads the table, not the file.
   - Each `AGD_EDGE_ADMINS` address gets a user row with an `owner` membership on org `default`.
   - In `cloud` mode, signups unverified for 7 days are purged.
4. **Infisical hydration**, then `migrate_inline_to_secrets()`, which moves inline instance API keys from the instance records into the secret store as `$N8N_KEY_<name>` references.
5. **Feature switch carry-over** (`features.carry_legacy_overrides()`). A `feature_overrides.<id> = false` for `dashboard_mcp`, `log_streaming`, `external_secrets` or `sso_ldap` switches that feature off as a feature override. Runs once; the setting `_migrations.feature_overrides_carried_v1` records it.

Everything after step 3 is optional: a failure is logged, the app keeps starting and the log ends with `started degraded, failed subsystems: <names>`. `GET /readyz` answers without a session in every auth mode: `200` with `status` `ok` or `degraded`, the `failed` list and each subsystem's state, and `503` while the app is starting or when the database does not answer a ping within 3 seconds. It returns names and states only; the error is in the log. The deploy packages still probe `/api/auth/state`.

The JSON files are never deleted. Edits to `users.json` and `api_keys.json` no longer change anything a running install reads for sign-in or the public API, and a renamed `*.imported-<date>` file is never read again. See [backup-restore.md](backup-restore.md) for what to do with the renamed files.

List applied migrations:

```bash
docker compose exec postgres psql -U agd -d agd -c "SELECT version, name FROM schema_migrations ORDER BY version;"
```

## Settings that changed since September 2026

| Change | Since | Action |
|---|---|---|
| CORS has no wildcard. Allowed origins are `AGD_PUBLIC_URL` plus `AGD_CORS_EXTRA_ORIGINS` | 2026-10-24 | If a browser on another origin calls the API, list that origin and restart |
| `AGD_AUTH_MODE` (`edge`, `local`, `cloud`). Unset keeps the old behavior (`edge`) | 2026-10-24 | None to stay on edge auth. To use the login page, set `local`, set `AGD_PUBLIC_URL`, and create the first owner at `/login` |
| Workspaces live in Postgres | 2026-10-28 | None; imported at first boot |
| Per-org ingest tokens exist beside `AGD_WEBHOOK_TOKEN` and `AGD_OTEL_TOKEN` | 2026-10-28 | None; the install tokens keep working and mean org `default` |
| The app container joins bundle networks itself and refuses one whose names collide with its own `DATABASE_URL` host | 2026-11-11 | If Workers reads unknown after a deploy, see [troubleshooting.md](troubleshooting.md) |
| Workers sampling runs every 5 s (`AGD_QUEUE_TICK_SEC`), was 15 s | 2026-11-22 | Expect about three times the `queue_samples` rows; retention is `AGD_QUEUE_SAMPLES_RETENTION_DAYS` (default 7) |
| `feature_overrides` in `config.json` is no longer read. `dashboard_mcp`, `log_streaming`, `external_secrets` and `sso_ldap` are switches under Settings > Features | 2026-11-23 | None for those four: a `false` is carried over once at boot. `notes = false` or `workflow_promotion = false` is not carried; switch Harness or Promote off in Settings > Features |
| The `billing` org role is gone (migration 023) | 2026-11-23 | Review former billing members in Settings > Organization: they are now `member` with no workspace role. IdP group rules that mapped to `billing` now map to `member` with no workspace roles |
| `X-Forwarded-Host` is read for the CSRF check only with `AGD_TRUST_FORWARDED_FOR=true`; `/ws` checks the upgrade's `Origin`; responses forbid framing | 2026-11-24 | Behind a TLS proxy in `local` or `cloud` mode, set `AGD_PUBLIC_URL` (or `AGD_TRUST_FORWARDED_FOR=true`), or writes answer `403 csrf_origin_mismatch`. Behind a proxy that rewrites `Host`, set `AGD_PUBLIC_URL`, or `/ws` closes with 4403. A page that embeds the app in a frame stops working |
| `cloud` mode refuses to start without `SECRET_KEY` in the environment. `edge` and `local` warn at every start while `data/.secret_key` is the key | 2026-11-24 | In `cloud` mode set `SECRET_KEY` to the content of `data/.secret_key` before the upgrade, then remove the file. Any other value makes stored secrets unreadable |
| The error, message and OTLP receivers refuse a call without a token in every mode. Before, `edge` and `local` accepted any caller when no install token was set | 2026-11-24 | Set `AGD_WEBHOOK_TOKEN` in the app and the same value as `AGD_WEBHOOK_TOKEN` in n8n's environment (the installed error handler reads it there), and `AGD_OTEL_TOKEN` in the app and the exporter. Or set `AGD_OPEN_INGEST=true` on a trusted network. Until then the Errors view only fills from the sync. The three packages under `deploy/` set `AGD_OPEN_INGEST=true` |
| Edge mode with `AGD_REQUIRE_AUTH=false` refuses to start | 2026-11-24 | Set `AGD_AUTH_MODE=local`, or `AGD_REQUIRE_AUTH=true` with `AGD_ADMIN_TOKEN` or an authenticating proxy, or `AGD_ALLOW_OPEN_EDGE=true` to keep the open install. `docker-compose.yml` sets the opt-out itself; a bare `uvicorn` run and `docker-compose.staging.yml` do not |
| Start, stop, restart, pause, recreate and destroy in the Containers view and on `/api/containers` act only on containers this app deployed (label `ageniusdesk.*`). Any other container answers 403 and its buttons are disabled | 2026-11-24 | To keep managing every container of the host from n8n Agency, set `AGD_CONTAINERS_SCOPE=all`. List, inspect and logs are unchanged |
| On an open install, organisation administration (`/api/orgs/default/*`: members, invites, domains, identity provider, API keys, ingest tokens) needs the admin token. A caller with no identity is a member of `default`, no longer its owner | 2026-11-24 | Send the `AGD_ADMIN_TOKEN` bearer, or use "Unlock installation administration" in the UI. A script that created API keys or ingest tokens without a bearer on an open install needs the bearer now |
| `deploy/enterprise-stack`: the proxy answers 403 on n8n's owner setup (`/rest/owner/setup*`) and on Infisical's first admin (`/api/v1/admin/signup*`, `/api/v1/admin/bootstrap*`) | 2026-11-24 | Run `docker compose run --rm stack-bootstrap` after `up`; it makes those calls on the `app` network. The setup pages in the browser cannot be submitted through the proxy. Caddy reads the file at start: `docker compose restart proxy` after the pull |
| A `$NAME` reference on an LLM Cost source or the LLM Cost MQTT login, in an n8n External Secrets connection, or as the n8n OIDC client secret needs an installation administrator. On a source or MQTT block that carries a reference, so does any change to its options | 2026-11-25 | An operator or workspace admin who managed these gets 403: an installation administrator makes the change (owner or admin of the first org; on an open install the `AGD_ADMIN_TOKEN` bearer or **Unlock installation administration**). References saved before the upgrade keep working and are not re-checked: review the LLM Cost sources and MQTT settings once |
| A queue Redis host override (`queue.redis_host`) gets the topology's Redis password only when an installation administrator saved it | 2026-11-25 | If an instance uses both an override and `redis.password_ref`, the Redis path on Workers fails with `password withheld` until an installation administrator saves the override again (Workers, queue settings). An override without a password is unchanged |
| Edge mode with the gate off ignores `X-Forwarded-User` and `Cf-Access-Authenticated-User-Email`. A name listed in `AGD_EDGE_ADMINS` is an operator and a member of `default` there, no longer admin and owner | 2026-11-25 | Set `AGD_REQUIRE_AUTH=true` if a proxy authenticates the callers, or use the `AGD_ADMIN_TOKEN` bearer. With the gate on nothing changes |
| Five wrong passwords or codes inside 15 minutes on `/api/auth/reauth`, `/mfa/disable`, `/mfa/recovery/regenerate` or `/password/change` end the session and lock those routes for that user for 15 minutes (`429 too_many_attempts`) | 2026-11-25 | Sign in again and wait out the lock. Sign-in itself is not locked by it |
| Renaming or archiving a workspace needs operator on that workspace. Outbound calls refuse four more cloud metadata addresses (`fd00:ec2::254`, `100.100.100.200`, `192.0.0.192`, `168.63.129.16`). LLM Cost sources, alert webhooks and the queue Redis probe dial only an address the outbound guard checked | 2026-11-25 | Nothing, unless a member renamed workspaces they only view, or a source, webhook or Redis sits on a link-local, multicast or reserved address |
| A community template (`data/templates/*.json`) with a field `type` outside `text`, `password`, `number`, `select`, `secret`, or a field `id` with characters other than letters, digits, `_` and `-`, is skipped | 2026-11-24 | Fix the field in the file. The log names the file and the field |
| Triage and agent run reports show an image as a link and raw HTML as text. Links open in a new tab | 2026-11-24 | Nothing |
| An open install (edge mode, `AGD_REQUIRE_AUTH=false`, `AGD_ALLOW_OPEN_EDGE=true`) is operator only. The browser gets 403 on every surface that needs an installation administrator: the setup wizard's stack, secrets, AI assistant and credential sync steps and its `setup-complete` call, Secrets (store, Infisical, Agent Vault), API keys and the other `/api/admin` settings, Containers and Docker hosts, Kubernetes, module install and removal, MCP servers, assistant settings and knowledge files, the Harness vault, Second Brain, agent sessions, runs and the Agent Builder, the LangGraph fleet routes and Triage with AI, backup settings and Run now, notification route changes, credential sync and promotion's credential provisioning, instance placement and `$NAME` references on an instance | 2026-11-24 | Set `AGD_ADMIN_TOKEN` (long, random) and restart, then choose **Unlock installation administration** in the account menu at the bottom of the sidebar; the token is held in that page until Lock or reload. Or set `AGD_AUTH_MODE=local` and sign in as the owner. Without `AGD_ADMIN_TOKEN` the unlock is not offered and the UI says so. Scripts send `Authorization: Bearer <AGD_ADMIN_TOKEN>`. Connecting an existing n8n with a typed API key and the workflow views keep working as an operator. Table of routes: [security.md](security.md#installation-administration-on-an-open-install) |
| With `AGD_AUTH_MODE=local`, the instance switcher changes only the signed-in user's own browser session. The installation default (what API keys, the dashboard MCP token and error webhooks that name no instance use) is a separate value | 2026-11-24 | If machine callers should use another instance, an installation administrator (owner or admin of the first org) opens Settings › Instances and clicks **Make default** on it. Edge mode is unchanged: switching sets the default for everyone |
| Containers deployed from a template publish on `127.0.0.1` unless **Bind address** is `0.0.0.0` | 2026-11-24 | To reach a new n8n or database from another machine, or on a remote Docker host, deploy it with Bind address `0.0.0.0`. Running containers are untouched and a recreated bundle keeps its old address |
| `deploy/enterprise-stack` Caddy and the `entstack-platform` Ingress (Traefik) drop client-sent `X-Forwarded-User` and `Cf-Access-Authenticated-User-Email` | 2026-11-24 | If a proxy in front of them sets one of those headers, see Edge mode in [security.md](security.md) |
| Calls to an n8n instance, an MCP server, Ollama and Qdrant refuse link-local, multicast and reserved addresses, and honour `AGD_EGRESS_ALLOW_CIDRS` | 2026-11-24 | Nothing for a target on loopback, a private range or the internet. If `AGD_EGRESS_ALLOW_CIDRS` is set, add the ranges of your n8n instances, MCP servers, Ollama and Qdrant to it. In cloud mode a target on a private or loopback address needs its range in `AGD_EGRESS_ALLOW_CIDRS` |
| `AGD_AGENTS_ENABLED=false`, or unset on an install without the `langgraph` extra, turns the agent builder, register, graph, triage and run-start routes off (404 `agents_disabled`) | 2026-11-24 | Set `AGD_AGENTS_ENABLED=true` to keep the Agent Builder files and assist routes on an install without the extra |
| The three fleet agents that write to n8n (remediator, incident-pipeline, autonomous-incident-pipeline) default to `claude-sonnet-5-5`, was `claude-sonnet-4-6`. New workspace agents and Agent Builder templates default to `claude-haiku-5-5` | 2026-11-24 | None unless a per-agent model or a `*_MODEL` env var is set: those win and are not changed. An install pinned to an older Claude model keeps working while the provider serves it |
| The model suggestion lists hold current ids only (Claude 5.5 and Fable 5.2, `gpt-6-luna` and the 6.1 models). Older ids are no longer suggested when a provider's live model list cannot be read | 2026-11-24 | None. A saved older model stays selected; the live list still shows whatever the provider serves |
| The bundled `youtube-research` module is 0.3.1: its direct calls follow the model family (no `temperature` for Claude 5 and current OpenAI models, the Responses API for those OpenAI models) | 2026-11-24 | Reinstall the module from Settings > Modules > Bundled to pick it up. The installed copy under `data/modules/` is what runs |
| Text n8n Agency writes into other systems says n8n Agency: the label of a newly minted n8n API key and of a new log streaming destination, alert and test messages, ticket text, the Slack app manifest, the Home Assistant device manufacturer, the `X-Title` sent to OpenRouter, the MCP client name (`n8n-agency`) | 2026-11-24 | None. Existing keys, destinations and tickets keep their text. A filter or rule that matched the word AgeniusDesk in a message needs the new name |
| Instances, secrets, secret scopes, MCP servers, feature switches, assistant config, settings, Docker hosts, clusters, module endpoints and credential mirrors live in Postgres (migration 026). `data/config.json`, `data/secrets.json` and five more files are imported at first boot and renamed to `<name>.imported-<date>` | 2026-11-24 | Back up Postgres and the encryption key before the upgrade. Afterwards the database dump is the backup of instances and secrets; a copy of `data/config.json` and `data/secrets.json` is not. Do not edit those files by hand any more: a file put back next to live rows is ignored with a warning. Tooling that wrote `config.json` to add an instance must use the API. With more than one replica set `SECRET_KEY` in the environment. Remove the renamed files once a newer database dump exists ([backup-restore.md](backup-restore.md)) |
| `AGD_STATE_SYNC_SEC` (default `2`): how often a replica checks for state another replica wrote | 2026-11-24 | None for one replica. With several, a change made on one replica shows on the others within this many seconds |
| A viewer can no longer delete messages, change the saved theme, or change and fire notification routes | 2026-11-24 | Give the member the operator role. A viewer's theme choice still applies to the open page. `/api/notifications` writes need an installation operator: in edge mode with `AGD_REQUIRE_AUTH=false`, send the `AGD_ADMIN_TOKEN` bearer |
| Every response carries a Content-Security-Policy. Scripts, styles, fonts, images and requests load from the app's own origin only. marked, CodeMirror and Monaco are served from `/vendor/` | 2026-11-24 | The policy is report-only in this release (`AGD_CSP_REPORT_ONLY`, default `true`): the browser console names what it would block and nothing is blocked, except framing. If a proxy injects a script into the pages (for example an analytics beacon), or a community module's frame loads from another host, the console shows it; remove the injection, then set `AGD_CSP_REPORT_ONLY=false` to enforce. The next release enforces by default. Update an installed YouTube Research module in Settings > Modules: the old copy imports marked from esm.sh and shows Markdown as plain text until then. See [security.md](security.md) |
| The `infra-bus` agent and the `/infra` Slack command are removed. Slack mentions, direct messages and `POST /api/agent_chat/investigate` run `AGENT_CHAT_DEFAULT_AGENT`, else `error-triage` | 2026-11-24 | Remove `FLEET_MEMORY_HOST_PATH`, `INFRA_BUS_*` and `AGENT_CHAT_APPROVERS` from `.env`; they are no longer read. Delete the `/infra` command from the Slack app. Set `AGENT_CHAT_DEFAULT_AGENT` to pick another agent |
| Every response carries a Content-Security-Policy. Scripts, styles, fonts, images and requests load from the app's own origin only. marked, CodeMirror and Monaco are served from `/vendor/` | 2026-11-24 | If a proxy injects a script into the pages (for example an analytics beacon), or a community module's frame loads from another host, set `AGD_CSP_REPORT_ONLY=true`, read the browser console, then remove the injection. Update an installed YouTube Research module in Settings > Modules: the old copy imports marked from esm.sh and shows Markdown as plain text until then. See [security.md](security.md) |
| The `infra-bus` agent and the `/infra` Slack command are removed. Slack mentions, direct messages and `POST /api/agent_chat/investigate` run `AGENT_CHAT_DEFAULT_AGENT`, else `error-triage` | 2026-11-24 | Remove `FLEET_MEMORY_HOST_PATH`, `INFRA_BUS_*` and `AGENT_CHAT_APPROVERS` from `.env`; they are no longer read. There is no approver map: only the Slack user in `AGENT_CHAT_ADMIN_SLACK_ID` may run an agent from Slack or approve or reject a paused run, so anyone who approved through the map now gets "Installation Slack administrator required". Delete the `/infra` command from the Slack app. Set `AGENT_CHAT_DEFAULT_AGENT` to pick another agent |
| The Analytics view and `/api/analytics` are removed | 2026-11-24 | None. Bookmarks to `/analytics` open the Overview |
| The `digest` and `reflect` compose profiles and their services are removed from `docker-compose.yml` | 2026-11-24 | Stop and remove the two containers if you ran them (`docker compose --profile digest --profile reflect down` on the old commit, before the pull). The code is on the branch `archive/pre-cleanup-2026-11-24` |
| Second Brain search: `QDRANT_URL`, `SB_COLLECTIONS` and `EMBED_BASE_URL` have no default | 2026-11-24 | Set all three to keep the Qdrant part of the search. Unset, it answers `configured: false` |
| Start-up no longer reads the Infisical folder `/ai` | 2026-11-24 | If provider keys or `SLACK_WEBHOOK_URL` came from `/ai`, move them into the folder in `INFISICAL_PATH`, or set them in the environment |
| New installs seed notification routes with no channel, and only `errors.n8n_workflow`, `errors.p0`, `incident.escalation` and `backup.failure` | 2026-11-24 | New install: name a channel per route with `PATCH /api/notifications/config/{event_class}`; until then the route sends nothing. Existing install: the rows seeded earlier, with the `#agenius-*` channel names, are kept. Change or clear them with the same call |
| `AGD_AUTH_MODE=cloud` refuses to start. Cloud mode (self-signup, social sign-in, several organizations per user) is not supported in this release | 2026-11-24 | Set `AGD_AUTH_MODE=local`. Accounts stay in Postgres; `local` mode has one org (`default`) and no signup. For development or tests, `AGD_ALLOW_CLOUD_MODE=true` starts cloud mode with a warning |
| No base compose file mounts the Docker or Podman socket into the app. The mount is an overlay: `docker-compose.docker-socket.yml` (for `docker-compose.yml` and `docker-compose.test.yml`), `deploy/enterprise-stack/compose.docker-socket.yaml`, `deploy/local-podman/compose.docker-socket.yaml` | 2026-11-24 | `docker-compose.yml` and `docker-compose.test.yml`: if you use the Containers view, the wizard's stack deploy, community modules in `container` isolation, or the Workers view and per-role health of an instance that runs as containers on the same host, add the overlay to every compose command, for example `docker compose -f docker-compose.yml -f docker-compose.docker-socket.yml up -d --build`. Otherwise nothing: the Containers view reads "Docker is not connected" and the rest works. `deploy/enterprise-stack` and `deploy/local-podman` keep the socket: add `COMPOSE_FILE=compose.yaml:compose.docker-socket.yaml` to the package's `.env` before the next `up` (in `deploy/enterprise-stack`, `scripts/gen-env.sh` adds it), or the next `up` removes the mount. Containers already deployed keep running either way. The Helm chart is unchanged; it never mounted a socket |
| Every write under `/api/` needs the operator role unless the route is on the opt-out list in `backend/write_gate.py` | 2026-11-24 | Nothing for an install whose callers are operators, admins, API keys or ingest tokens. A script that writes with a viewer's session gets `403 Requires the operator role`: give the member the operator role. The list is in [api-reference.md](api-reference.md) |
| The image runs as uid and gid 10001, not root. A data volume written by an older image belongs to root, and the app refuses to start on it (`StartupRefused`, the log names the paths) | 2026-11-24 | Hand the volume over once, see "Running as uid 10001" below. On Docker Engine for Linux also set `DOCKER_GID`. To stay on root, set `AGD_UID=0` and `AGD_GID=0` |

Switching an existing install from `edge` to `local`: users imported from `users.json` sign in with their old password if their username was an email address. Addresses in `AGD_EDGE_ADMINS` already hold an owner membership but have no password identity.

## Running as uid 10001

Since 2026-11-24 the image runs as user `agd`, uid and gid 10001. The code under `/app` is root-owned and read-only to it; `/app/data` is the writable path. A new install needs nothing: a fresh named volume takes its ownership from the image.

An install that ran an older image has a root-owned data volume. The new image refuses to start on it and logs which paths it cannot read or write. Do this once per install, before or after pulling:

| Package | Command |
|---|---|
| `docker-compose.yml` | `docker compose run --rm --no-deps --user 0:0 --entrypoint chown dashboard -R 10001:10001 /app/data` |
| `docker-compose.staging.yml` | The same, with `-f docker-compose.staging.yml` |
| `deploy/enterprise-stack` | `docker compose run --rm --no-deps --user 0:0 --entrypoint chown agd -R 10001:10001 /app/data` |
| `deploy/local-podman` | `podman compose run --rm --no-deps --user 0:0 --entrypoint chown agd -R 10001:10001 /app/data` |
| `deploy/enterprise-stack-k8s` | Nothing by hand. Upgrade the chart, not only the image: the `data-ownership` init container does it (`agd.fixDataOwnership`, default `true`) |
| Any other `docker run` or `podman run` | `<engine> run --rm --user 0:0 -v <data volume>:/app/data <image> chown -R 10001:10001 /app/data` |

Then start the stack as usual. The step is safe to repeat.

The engine socket. The Containers view, bundle deploys and container-isolated modules need `/var/run/docker.sock`, and uid 10001 reaches it only through the group that owns it inside the container. The socket overlays (`docker-compose.docker-socket.yml`, `compose.docker-socket.yaml`) add that group with `group_add`, from `DOCKER_GID`, default `0`. Without the overlay there is no socket and no extra group:

| Engine | Group of the socket inside the container | `DOCKER_GID` |
|---|---|---|
| Podman, rootless (checked on a Podman 6.1 machine on 2026-11-24) | `0` | Leave unset |
| Docker Desktop, rootful Podman | Expected `0`, not checked | Leave unset; if the start-up log names another group, set that |
| Docker Engine on Linux | The host's `docker` group | `stat -c %g /var/run/docker.sock`, written to `.env` |

A socket the process cannot open is logged at start with the group to add. Access to the socket is control of the engine: adding the group gives the app user what root in the container had there.

Other writable mounts. A host directory bind-mounted into the container must be writable by uid 10001. In `docker-compose.yml` that is the fleet memory directory (`FLEET_MEMORY_HOST_PATH`, default `./data/fleet-memory`): on a Linux host run `chown -R 10001:10001` on it.

To keep an install on root, set `AGD_UID=0` and `AGD_GID=0` in the compose env file (`user: "0:0"` in your own compose, `agd.podSecurityContext` in the chart values). Nothing else changes.

On an SELinux host a one-off container reads a named volume only with labelling off. `docker-compose.yml` and `deploy/local-podman` set `security_opt: label=disable` on the service, which `compose run` inherits. With the other compose files, or with plain `podman run`, add `--security-opt label=disable` to the one-off command.

## Dashboard-only compose (`docker-compose.yml`, project `agdenterprise`)

```bash
git pull
docker compose up -d --build
```

`--build` is required for any change: the image holds `backend/` and `frontend/`.

With container management on, pass the overlay on every command: `docker compose -f docker-compose.yml -f docker-compose.docker-socket.yml up -d --build`. The platform Compose and local Podman packages have the same overlay as `compose.docker-socket.yaml` and include it through `COMPOSE_FILE` in their `.env`.

## Platform package, Docker Compose (`deploy/enterprise-stack/`)

```bash
git pull
docker compose up -d --build agd
```

The service is `agd`.

## Platform package, Kubernetes (`deploy/enterprise-stack-k8s/`)

Rebuild the image, push or re-import it on the nodes, then:

```bash
kubectl -n entstack rollout restart deploy/entstack-agd
```

The first upgrade to an image from 2026-11-24 or later needs the chart as well, because the image no longer runs as root: run `install.sh` again (or `helm upgrade` the `entstack-platform` release from this checkout). The chart sets the pod's user and hands the data volume over. A restart on the old chart leaves the pod refusing to start on its root-owned volume.

The Deployment uses the `Recreate` strategy with one replica, so the app is down while the new pod starts and migrates.

## Local Podman (`deploy/local-podman/`)

```bash
git pull
podman compose up -d --build agd
```

## n8n version bumps

- **Compose package:** set `N8N_VERSION` in `deploy/enterprise-stack/.env`, then `docker compose pull` and `docker compose up -d`. The same variable tags the `n8nio/runners` image. Workers and the webhook processor start after `n8n-main` is healthy.
- **Kubernetes package:** set `image.tag` in `deploy/enterprise-stack-k8s/n8n-values.yaml` and run `install.sh` again.

## Rolling back

Code, dashboard-only compose:

```bash
git checkout <previous-sha>
docker compose up -d --build
```

Platform Compose is the same with service `agd`. On Kubernetes, load the previous image and restart the Deployment.

Schema: the runner only goes forward. Each migration from 001 to 031 has an `NNN_rollback.sql` beside it; `000_baseline` has none. They are never run automatically. An older build started against a newer schema does not undo anything, and nothing guarantees it works. To go back:

1. Stop the app.
2. Restore the Postgres dump and data volume taken before the upgrade. This is the supported path.
3. Only if no backup exists: apply the rollback files by hand with `psql`, newest first. Read each file first: they drop tables, and only some of them remove their own row from `schema_migrations`. Delete the remaining rows yourself, or the runner will skip those versions on the next start.

Migrations 015 to 019 created the account, session and workspace tables. Rolling back past them removes every account created since.
