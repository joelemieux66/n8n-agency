# Local n8n Agency on Podman

n8n Agency, its own Postgres, a loopback edge proxy, an OTel collector and Jaeger on one Mac, attached to an n8n lab instance (`n8n-lab`) that runs in another compose project. Compose project `agd-local`.

The stack joins the external network `workflow-lab_default`. Start the n8n lab stack first, or `podman compose up` fails on the missing network.

| Service | Reach it at | Notes |
|---|---|---|
| `edge` (Caddy) | `http://localhost:3100` (`AGD_PORT`), loopback only | Browser entry. Drops `Cf-Access-Authenticated-User-Email` and sets `X-Forwarded-User` to `AGD_EDGE_USER` |
| `agd` | `agd:3000` on the lab network | No host port. Scripts use the `AGD_ADMIN_TOKEN` bearer through the edge |
| `postgres` | internal network only | Postgres 16, database `agd` |
| `otel-collector` | `otel-collector:4318` (HTTP) and `:4317` (gRPC) on the lab network | Forwards to `agd` and Jaeger |
| `jaeger` | `http://localhost:16686`, loopback only | Second trace store |

## Auth

Edge mode with `AGD_REQUIRE_AUTH=true`. The `edge` proxy asserts one identity for every browser request, and `AGD_EDGE_ADMINS` is set to the same value, so the browser is always admin. Set `AGD_EDGE_USER` in `.env` to your own address; the compose default is a fixed address.

`agd` is also on the lab network. Any container on that network can call `agd:3000` directly with its own `X-Forwarded-User` header and is trusted. Treat this stack as a single-user lab, not a shared host.

## Up

```sh
scripts/gen-env.sh
podman compose up -d --build
N8N_OWNER_EMAIL=<lab owner email> N8N_OWNER_PASSWORD=<from your secret manager> \
  python3 scripts/register-n8n.py
```

`scripts/gen-env.sh` writes `.env` (mode 600) with random `POSTGRES_PASSWORD`, `AGD_ADMIN_TOKEN`, `AGD_SECRET_KEY`, `AGD_OTEL_TOKEN`, `AGD_PORT=3100` and `COMPOSE_FILE=compose.yaml:compose.docker-socket.yaml` (the Podman socket overlay, see Details). It refuses to overwrite an existing `.env`.

Do not type the owner password on the command line. Inject both variables from your secret manager's run wrapper. The script also accepts `N8N_LAB_OWNER_EMAIL` and `N8N_LAB_OWNER_PASSWORD`.

`scripts/register-n8n.py` runs on the host, is idempotent, and records ids (no secrets) in `.state.json`:

1. Logs in to n8n as the owner and creates a temporary API key.
2. Adds the instance to n8n Agency (`AGD_INSTANCE_NAME`, default `n8n-lab`) with the owner login.
3. Has n8n Agency mint its own scoped key, then deletes the temporary key.
4. Creates the log-streaming destination with groups `n8n.workflow` and `n8n.audit`. This step fails if the lab instance is not licensed for log streaming.

Overrides: `N8N_HOST_URL` (default `http://localhost:5678`), `N8N_NET_URL` (`http://n8n-lab:5678`), `AGD_NET_URL` (`http://agd:3000`).

## Optional settings in `.env`

| Variable | Effect |
|---|---|
| `AGD_EDGE_USER` | Identity the edge proxy asserts, and the edge admin |
| `AGD_PORT` | Host port of the edge proxy, default 3100 |
| `PODMAN_SOCK` | Machine-side Podman socket the overlay `compose.docker-socket.yaml` mounts at `/var/run/docker.sock`. Default `/run/user/501/podman/podman.sock`. Not mounted without the overlay |
| `COMPOSE_FILE` | The compose files every `podman compose` command here reads. `compose.yaml:compose.docker-socket.yaml` (written by `gen-env.sh`) mounts the Podman socket; `compose.yaml` runs without it |
| `TARGETARCH` | Image build architecture, `amd64` or `arm64`; default: the build host's |
| `AGD_HOST_ALIAS` | One host name that resolves to the Podman host (`host-gateway`) from inside `agd`. Use it for an instance reached through a forwarder on this machine, so the name survives a container recreate. Unset, it maps a name under `.invalid` and changes nothing. Added 2026-11-22 |
| `AGD_LLM_PULL_INSTANCES` | Instance names or ids whose model usage is pulled from execution history |
| `INFISICAL_HOST`, `INFISICAL_MACHINE_IDENTITY_CLIENT_ID`, `INFISICAL_MACHINE_IDENTITY_CLIENT_SECRET`, `INFISICAL_PROJECT_ID`, `INFISICAL_ENV`, `INFISICAL_PATH` | Passed through to `agd` for the Secrets view's Infisical tab. Empty by default. Added 2026-11-22 |

### Infisical settings without printing a value

`scripts/infisical-env.sh` writes the six `INFISICAL_*` lines into `.env`. It reads a machine identity (universal auth) from two secrets, `AGD_LOCAL_INFISICAL_CLIENT_ID` and `AGD_LOCAL_INFISICAL_CLIENT_SECRET`, through the `infisical` CLI, and takes the project id from `.infisical.json`. Values go into shell variables and the file only; the script prints their lengths.

```sh
SRC_DIR=<dir with .infisical.json> INFISICAL_HOST=<base URL the container can reach> scripts/infisical-env.sh
podman compose up -d agd
```

`SRC_ENV` (default `dev`) is the Infisical environment that holds the two secrets. `INFISICAL_ENV` (default `prod`) and `INFISICAL_PATH` (default `/`) are what the app will read. Requires an existing `.env`.

## Details

- `DATABASE_URL` points at the container name `agd-local-postgres-1`, not the service name. `postgres` also resolves on the lab and bundle networks, and n8n Agency refuses to join a bundle network that shadows its own database host.
- Container management is on by default. `compose.yaml` alone mounts no socket; the overlay `compose.docker-socket.yaml` mounts the Podman socket (`PODMAN_SOCK`) and sets `security_opt: label=disable` for it, and `COMPOSE_FILE` in `.env` adds the overlay to every `podman compose` command. n8n Agency then reads the lab n8n's containers (topology, per-role health, worker rows) and the Containers view lists this Podman machine through its Docker-compatible API, which is root on the machine. Start, stop, recreate and destroy act on containers n8n Agency deployed unless `AGD_CONTAINERS_SCOPE=all`. To run without the socket set `COMPOSE_FILE=compose.yaml` and run `podman compose up -d agd`; the Containers view then reads "Docker is not connected". A `.env` from before 2026-11-24 has no `COMPOSE_FILE` line: add it by hand. A Compose provider that does not read `COMPOSE_FILE` from `.env` needs it exported in the shell, or both `-f` flags on every command.
- The `agd` container runs as uid and gid 10001 (`AGD_UID`, `AGD_GID`; `0` and `0` for root). The Podman socket shows up inside the container as `root:root`, mode 660, so the socket overlay adds group `0` (`DOCKER_GID`). An `agd-data` volume from before 2026-11-24 needs the one-time `chown` in [`docs/upgrading.md`](../../docs/upgrading.md).
- Rootless Podman refuses host ports below 1024.
- `SECRET_KEY` comes from `AGD_SECRET_KEY` in `.env`. Back up `.env` with the `agd-data` volume.
- The collector stamps `agd.stack=local` and exports to `http://agd:3000/api/otel` with `Authorization: Bearer AGD_OTEL_TOKEN`, and to `jaeger:4317`.
- The error and message webhooks accept a call without a token (`AGD_OPEN_INGEST` defaults to `true` in `compose.yaml`). To close them, set `AGD_WEBHOOK_TOKEN` in `.env` and in the lab n8n's environment, then `AGD_OPEN_INGEST=false`.
- n8n's own OTel export settings live in the n8n lab stack, not here. Point its exporter at `otel-collector:4318`.

## Verify

1. `http://localhost:3100` loads the app.
2. Settings, Instances lists `n8n-lab`.
3. Run a workflow on the lab instance. `GET /api/n8n/events` returns the workflow event. With the lab's OTel exporter pointed at the collector, the trace shows under Observe and in Jaeger.
