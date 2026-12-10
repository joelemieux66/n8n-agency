Last updated: 2026-11-24

# Quickstart

This gets n8n Agency running and one n8n instance connected.

## Prerequisites

| Requirement | Detail |
|---|---|
| Docker | with the `docker compose` v2 plugin, or Python 3.11+ for bare metal |
| PostgreSQL | bundled by `docker-compose.yml`, or your own for bare metal |
| An n8n instance | Community, licensed or n8n Cloud, reachable from wherever n8n Agency runs |

## Docker

```bash
git clone git@github.com:joelemieux66/n8n-agency.git
cd n8n-agency
cp .env.example .env        # set POSTGRES_PASSWORD
docker compose up -d --build       # or: podman compose up -d --build
```

The bundled `postgres` service starts first and the `dashboard` service waits for its healthcheck (`docker-compose.yml`). `DATABASE_URL` is built from `POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB`; only `POSTGRES_PASSWORD` has no default.

Open `http://localhost:3000`. The dashboard is published on `127.0.0.1` only; `AGD_BIND_ADDR=0.0.0.0` in `.env` opens it to the network.

### What the bundled compose lets you do without a login

The bundled compose starts an open install: there is no login, and everyone who reaches the port is an operator. An operator can connect an n8n that already runs (URL plus an API key you type), and use the workflow, error, promote and backup views.

Installation administration is separate and locked until you take one of two steps:

- Set `AGD_ADMIN_TOKEN` in `.env` to a long random value and restart. Then open the account menu at the bottom of the sidebar and choose **Unlock installation administration**. The token stays in that page's memory until you lock, reload or close it.
- Or set `AGD_AUTH_MODE=local` in `.env`, restart, and create the owner account at `/login`.

Locked means these answer 403: the setup wizard's stack, secrets, AI assistant and credential sync steps, and the Containers, Kubernetes, Secrets, MCP servers, Modules, assistant settings, Harness, Agents and backup settings surfaces. The wizard's first step says which of the two steps applies to your install. The full list is in [security.md](security.md#installation-administration-on-an-open-install).

### Container management is opt-in

`docker-compose.yml` does not mount the Docker or Podman socket since 2026-11-24. To use the Containers view, or the wizard path that deploys n8n for you, start with the overlay:

```bash
docker compose -f docker-compose.yml -f docker-compose.docker-socket.yml up -d --build
```

Pass both `-f` flags on every later `docker compose` command for this stack; an `up` without the overlay removes the mount. `DOCKER_SOCK` in `.env` names another socket path, for example rootless Podman. With the socket the dashboard can manage every container on the host, which is root on that host, so add it only where that is accepted. Container routes need an installation administrator. Without it the Containers view reads "Docker is not connected" and nothing else fails.

## Bare metal

Python 3.11 or newer and a PostgreSQL you point `DATABASE_URL` at. There is no SQLite fallback.

```bash
git clone git@github.com:joelemieux66/n8n-agency.git
cd n8n-agency
pip install .               # extras: '.[assistant,langgraph,s3,modules,youtube,slack]' is what the image has
cp .env.example .env        # set DATABASE_URL and AGD_AUTH_MODE=local
python -m uvicorn backend.main:app --host 0.0.0.0 --port 3000 --no-access-log
```

With no `AGD_AUTH_MODE` the app runs edge mode and refuses to start until `.env` sets `AGD_REQUIRE_AUTH=true` or, for a port only you can reach, `AGD_ALLOW_OPEN_EDGE=true`.

The dashboard disables Uvicorn access logs because older sign-in links can contain bearer credentials. Configure reverse proxies, load balancers and tracing to omit request URLs, query strings and bodies for `/login`, `/login/*`, `/invite/*` and `/api/auth/*`. New signup, reset and invitation emails keep the token in a browser fragment. The browser submits it in the request body.


## Choose how people sign in

Set `AGD_AUTH_MODE` before the first start. Unset means `edge`.

| Mode | Use when | First step |
|---|---|---|
| `edge` | A proxy in front authenticates (Cloudflare Access, an ingress with forward auth), or the dashboard is only reachable by you | Set `AGD_REQUIRE_AUTH=true` and `AGD_ADMIN_TOKEN`. With the gate off the app refuses to start unless `AGD_ALLOW_OPEN_EDGE=true`; every caller is then an operator, and installation administration still needs the bearer, which the browser sends after **Unlock installation administration** in the account menu. The bundled compose sets that opt-out on its `127.0.0.1` port |
| `local` | The team signs in with accounts | Open `/login` and create the owner. Invite members from Settings, Organization |

`cloud` mode (self-service signup, several organizations) is not supported in this release: the app refuses to start with `AGD_AUTH_MODE=cloud`.

`AGD_PUBLIC_URL` should be the URL browsers use. Its origin is the allowed CORS origin, and n8n uses it to reach the dashboard. Details: [sign-in.md](sign-in.md).

## The setup wizard

The first load with no instance configured opens the setup wizard (`frontend/js/wizard.js`). It is skipped once `setup_complete` is set or any instance is stored (`is_setup_complete()` in `backend/config.py`).

The path "Stand up my stack on this host" deploys into the Docker daemon the dashboard can reach. It is labelled Recommended only when `GET /api/containers/status` answers `reachable: true`, and it sets `setup_complete` only after its n8n container is up. Without the Docker socket overlay (the default), the wizard says it cannot reach Docker and preselects "I already have n8n running".

## Connect an n8n instance

Add an instance from **Settings**, tab **Instances** (`POST /api/n8n/instances`, `backend/modules/n8n_proxy/router.py`).

**Licensed instance:** enter the owner login. n8n Agency logs in over the session transport and mints its own scoped API key (`backend/n8n_keys.py`); n8n does not widen a key's scopes after creation, so a hand-typed key can block a feature later. The instance row then shows its capability record (edition, plan, which licensed endpoints answered) and offers push events, vault, projects and identity.

**Community instance:** enter an API key. Events come from execution polling. For immediate failure notification, import `backend/n8n_workflows/global-error-handler.json` into the instance, point its HTTP Request node at `http://<dashboard-host>:3000/api/errors/webhook`, and set it as n8n's error workflow. The n8n host has to reach that port: set `AGD_BIND_ADDR=0.0.0.0` or put a proxy in front.

**n8n Cloud instance:** enter an API key. To see model spend, add the instance name or id to `AGD_LLM_PULL_INSTANCES`; see [llm-cost.md](llm-cost.md).

## What to turn on next

| Want | Do |
|---|---|
| Traces and model cost per execution | Set `AGD_OTEL_ENABLED=true` and `AGD_OTEL_TOKEN`, point n8n's OTLP exporter at the dashboard or at a collector that forwards to it. [observe-and-reliability.md](observe-and-reliability.md) |
| Queue and worker monitoring | Open Workers. Each queue-mode instance shows its three sources (n8n metrics, Redis, worker health); Diagnose names what a failing source needs, and the instance card takes a Redis host override. [workers-and-queues.md](workers-and-queues.md) |
| Billed model spend per instance | Add a spend source under LLM Cost, Sources, and link it to the instance its key pays for. [llm-cost.md](llm-cost.md) |
| Fewer menu items | Pick a profile under Settings, Features. [features-and-profiles.md](features-and-profiles.md) |
| The whole platform | `deploy/enterprise-stack/` (Docker Compose) or `deploy/enterprise-stack-k8s/` (Helm) stand up licensed n8n in queue mode, Postgres, Redis, Infisical, an OTel collector and n8n Agency together |

Everything else: [index.md](index.md).
