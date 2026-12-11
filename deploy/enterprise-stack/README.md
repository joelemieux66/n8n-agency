# Enterprise stack (Docker Compose)

Kubernetes version of the same stack: [`../enterprise-stack-k8s/`](../enterprise-stack-k8s/README.md).

One directory that stands up n8n in queue mode, its data layer, Infisical, an OpenTelemetry collector and n8n Agency, then registers the n8n instance in n8n Agency. Compose project `entstack`. Spec: `docs/specs/2026-09-20-enterprise-stack-compose.md`.

## Services

| Service | Image | Notes |
|---|---|---|
| `postgres` | `postgres:17-alpine` | One server, three roles and databases (`n8n`, `agd`, `infisical`) created by `stack-init` (`scripts/init-db.sh`) |
| `redis-n8n`, `redis-infisical` | `redis:7-alpine` | No persistence |
| `n8n-main`, `n8n-webhook`, `n8n-worker-1` | `n8nio/n8n:${N8N_VERSION}` (default 2.37.10) | Queue mode. Main has production webhooks off and queue metrics on |
| `runner-main`, `runner-webhook`, `runner-worker-1` | `n8nio/runners:${N8N_VERSION}` | One external task runner per n8n process |
| `n8n-worker-2`, `runner-worker-2` | same | Profile `two-workers` only |
| `infisical` | `infisical/infisical:${INFISICAL_VERSION}` | |
| `otel-collector` | `otel/opentelemetry-collector-contrib` | Stamps `agd.instance.name`, forwards to n8n Agency |
| `agd` | built from the repo root, tag `agdenterprise:entstack` | n8n Agency. Mounts the Docker socket |
| `proxy` | `caddy:2-alpine` | Ports 80 and 443. Internal CA (`local_certs`) |
| `stack-bootstrap` | `python:3.12-slim` | One-shot, profile `bootstrap` |

Networks: `edge`, `app`, and `data` (internal). Only `proxy` publishes ports.

## Prerequisites

- A Docker host with Docker Engine and compose v2. The memory limits in `compose.yaml` add up to about 13 GB with one worker and about 16 GB with the second worker pair.
- DNS for `n8n.<domain>`, `agd.<domain>` and `vault.<domain>` pointing at the host.
- This repo checked out on the host; the `agd` image builds from it.
- Optional: an n8n Enterprise activation key. Without it the stack runs as Community and the bootstrap skips the licensed steps. Run the bootstrap again after activation.

## Up

```sh
cp .env.example .env
scripts/gen-env.sh                      # fills the generated values, sets mode 600
$EDITOR .env                            # STACK_DOMAIN, N8N_OWNER_EMAIL, INFISICAL_ADMIN_EMAIL, N8N_LICENSE_ACTIVATION_KEY
docker compose up -d --build
docker compose run --rm stack-bootstrap
```

The proxy is up before the bootstrap has created the n8n owner and the Infisical admin. `caddy/Caddyfile` answers 403 on the calls that create them: `/rest/owner/setup*` on `n8n.<domain>`, `/api/v1/admin/signup*` and `/api/v1/admin/bootstrap*` on `vault.<domain>`. The bootstrap makes those calls on the `app` network, so nobody who reaches ports 80 and 443 first can claim either service. Setting either one up by hand in the browser does not work through the proxy; run the bootstrap.

`scripts/gen-env.sh` replaces the `__gen__`, `__gen_hex16__` and `__gen_b64_32__` placeholders and leaves filled values alone. It also adds `COMPOSE_FILE=compose.yaml:compose.docker-socket.yaml` when `.env` has no `COMPOSE_FILE` line, which gives n8n Agency the Docker socket; see [Container management](#container-management).

`stack-bootstrap` (`scripts/bootstrap.py`) is idempotent; done steps are recorded in the `bootstrap-state` volume and skipped. It:

1. Creates the n8n owner if the instance is fresh.
2. Sets up Infisical: admin, org, project and machine identities.
3. Registers the n8n instance in n8n Agency, refreshes its capability record, has n8n Agency mint its own scoped API key, and deletes the temporary key.
4. When n8n is licensed: turns on push events (log streaming), connects Infisical as n8n's external secrets provider and creates the workspace project. Configures n8n's OTel export when n8n offers the `otel:manage` key scope.

It ends by printing `INFISICAL_PROJECT_ID` and `INFISICAL_AGD_CLIENT_ID` and naming where the client secret is. Read the secret from the state volume into `.env` without echoing it to a shared terminal:

```sh
docker compose run --rm --entrypoint cat stack-bootstrap /state/bootstrap.json
```

The key is `infisical_identity_agd-ent.client_secret`. Add the three values to `.env` as `INFISICAL_PROJECT_ID`, `INFISICAL_AGD_CLIENT_ID` and `INFISICAL_AGD_CLIENT_SECRET`, then `docker compose up -d agd`. n8n Agency then hydrates its environment from Infisical path `/agd`, environment `prod`, at boot. That command prints every stored bootstrap secret; run it only where the output is not logged.

Trust the proxy's CA on your workstation:

```sh
docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt ./entstack-root.crt
```

## Sign-in

`compose.yaml` runs n8n Agency in edge mode with `AGD_REQUIRE_AUTH=true` and `AGD_ADMIN_TOKEN`. It does not set `AGD_AUTH_MODE` or `AGD_PUBLIC_URL`.

- Scripts and the bootstrap authenticate with `Authorization: Bearer <AGD_ADMIN_TOKEN>`.
- The browser UI does not send that bearer. For browser use, either put an authenticating proxy in front that sets `X-Forwarded-User` (and list admins in `AGD_EDGE_ADMINS`), or run local mode by adding `AGD_AUTH_MODE: local` and `AGD_PUBLIC_URL: https://agd.<domain>` to the `agd` service environment. See `docs/security.md`.
- The shipped `caddy/Caddyfile` removes `X-Forwarded-User` and `Cf-Access-Authenticated-User-Email` from every request to `agd.<domain>`, so a client cannot assert an identity. To authenticate at Caddy, add a `forward_auth` step inside the `route` block, after the two `request_header` lines. A proxy in front of Caddy that sets one of those headers has it removed too: delete the matching line only when nothing but that proxy can reach Caddy.
- Any container on the `app` network can call `agd:3000` directly, but its own identity header does not count: Caddy adds `X-AGD-Edge-Secret` with the value of `AGD_EDGE_SECRET`, and the app trusts an identity header only on a request that carries it. A `.env` made before this setting has no `AGD_EDGE_SECRET` line; add `AGD_EDGE_SECRET=__gen__` and run `scripts/gen-env.sh`, or the header is trusted from any container as before. Local mode does not trust the header at all.

## Verify

`scripts/verify.sh` (run on the host from this directory) checks service health, the n8n licence line, the three proxy routes, runner connections, the instance record in n8n Agency and the collector log. It ends with `verify: PASS` or exits 1.

## Operate

- Logs: `docker compose logs -f n8n-main` (or any service).
- Upgrade n8n: set `N8N_VERSION` in `.env`, `docker compose pull`, `docker compose up -d`. The runners use the same tag.
- Upgrade n8n Agency: `git pull`, then `docker compose up -d --build agd`. Migrations run at boot.
- Backups: `docker compose exec postgres sh -c 'pg_dumpall -U postgres > /backup/all-$(date +%F).sql'` writes into `./backups`. Also back up the `agd-data` volume and `.env`. Full procedure: `docs/backup-restore.md`.
- Bootstrap again any time: `docker compose run --rm stack-bootstrap`.
- Second worker pair: `docker compose --profile two-workers up -d`.
- More workers: copy the `n8n-worker-2` and `runner-worker-2` blocks. Each n8n process that runs code needs its own runner.
- Tuning in `.env`: `WORKER_CONCURRENCY` (default 10), `RUNNER_CONCURRENCY` (default 5), `N8N_LOG_LEVEL`, `TZ`, `STACK_INSTANCE_NAME` (default `ent-stack`).
- Executions are pruned after 336 hours (`EXECUTIONS_DATA_MAX_AGE`).

## Container management

`compose.yaml` alone does not give n8n Agency the Docker socket. The overlay `compose.docker-socket.yaml` mounts `/var/run/docker.sock` into the `agd` container, and this package runs with it by default: `.env` carries

```sh
COMPOSE_FILE=compose.yaml:compose.docker-socket.yaml
```

Compose reads that line on every command (`up`, `run`, `logs`, `scripts/verify.sh`), so no `-f` flag is needed. To run without the socket, set `COMPOSE_FILE=compose.yaml` and run `docker compose up -d agd`. A `.env` from before 2026-11-24 has no such line: run `scripts/gen-env.sh` again, or add it by hand. A Compose provider that does not read `COMPOSE_FILE` from `.env` needs it exported in the shell, or both `-f` flags on every command.

| | With the overlay (default) | Without the overlay |
|---|---|---|
| Containers view | Lists every container on this host. Start, stop, recreate and destroy act on containers n8n Agency deployed; `AGD_CONTAINERS_SCOPE=all` opens them to every container | "Docker is not connected" |
| This stack's n8n in n8n Agency | Topology, per-role health and the Workers view read from the compose project | Registered by URL. n8n Agency cannot read its topology, so the Workers view and the per-role health do not show its workers, webhook process and Redis |
| Reach of a compromised or misused app | Root on this host | The app's own data and credentials |

Container routes need an installation administrator in both cases. Without the socket an operator can still describe the topology on the instance record (queue mode, Redis as an external host); the code then samples Redis for the Workers view and leaves worker health ports unread. That path has not been run on this package.

## Known limits

- `AGD_TLS_VERIFY` is `"false"` in `compose.yaml`, because n8n sits behind Caddy's internal CA. That turns certificate checks off for every outbound call n8n Agency makes, including calls to public providers.
- `SECRET_KEY` for n8n Agency comes from `AGD_SECRET_KEY` in `.env`. Lose `.env` and the stored secrets cannot be decrypted.
- The `agd` container does not mount the Docker socket since 2026-11-24. See Container management below.
- The `agd` container runs as uid and gid 10001 (`AGD_UID`, `AGD_GID`). With the socket overlay it reaches the socket through `group_add`: set `DOCKER_GID` in `.env` to `stat -c %g /var/run/docker.sock` on Docker Engine for Linux; the default `0` fits Podman. An `agd-data` volume from before 2026-11-24 needs the one-time `chown` in [`docs/upgrading.md`](../../docs/upgrading.md).
- Traces: n8n exports to the collector, which forwards to `http://agd:3000/api/otel` with `Authorization: Bearer $AGD_OTEL_TOKEN`. Set `OTEL_EXPORTER_TO` and `OTEL_EXPORTER_AUTH` only to send them elsewhere. The bootstrap sets n8n's exporter through the settings API, which needs the `otel:manage` key scope, and skips the step when n8n does not offer that scope. Tracing itself needs no n8n licence; only custom span attributes are licensed. To export from an instance the bootstrap skipped, set `N8N_OTEL_ENABLED=true`, `N8N_OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318` and `N8N_OTEL_TRACES_PRODUCTION_ONLY=false` on the n8n services.
- The error and message webhooks (`/api/errors/webhook`, `/api/messages/webhook`) accept a call without a token: `compose.yaml` sets `AGD_OPEN_INGEST` to `true`, because the error handler the app installs on n8n sends no token. To close them, set `AGD_WEBHOOK_TOKEN` in `.env`, give n8n the same value as `AGD_WEBHOOK_TOKEN` in its environment, and set `AGD_OPEN_INGEST=false`. The OTLP receiver needs `AGD_OTEL_TOKEN` either way.
- The collector exports with `tls.insecure: true`.
- Compose reads `.env` literally. Never put `$(...)` in it.
- The `data` network is internal. Publish Postgres yourself if you need `psql` from the host.
- `compose.multimain.yaml`, `compose.tunnel.yaml` and `compose.s3.yaml` are named in the spec and do not exist.
