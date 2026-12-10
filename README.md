# n8n Agency

**The control plane for licensed n8n fleets and the agents around them.**

[![n8n Agency platform tour, 5:15 narrated walkthrough of the build of 2026-11-22](docs/images/tour-poster.jpg)](https://drive.google.com/file/d/1IxeONw8cZllfc-x2mf05AOUaTDCaJ1on/view)

**[Watch the 5:15 platform tour](https://drive.google.com/file/d/1IxeONw8cZllfc-x2mf05AOUaTDCaJ1on/view)** and the **[Workers view under load](https://drive.google.com/file/d/16pxgS7TjL2OBob9b13jqDG4wRxGGF7GB/view)** (internal Drive, build of 2026-11-22).

| Fleet | Workers and queues | Model spend per instance |
|---|---|---|
| ![Fleet: every instance with active workflows, error rate, recent runs and model spend](docs/images/fleet.png) | ![Workers: queue depth and worker pool over time, one row per worker](docs/images/workers.png) | ![Fleet, Spend tab: billed and read model spend by instance, source, workflow and model](docs/images/fleet-spend.png) |

n8n is the engine. Once a team runs it across environments, tenants or clusters, the questions move up a level: which instance is broken, is the queue keeping up, what do the models cost and who pays, who owns which project, where do the secrets come from, how does a workflow get from dev to prod without a silent green-but-broken import, and how does the whole stack get stood up again next quarter. n8n Agency answers those from one console.

n8n Agency is the private Enterprise line of AgeniusDesk. It is Postgres-only, it drives n8n's own licensed features when an instance has them and supplies the equivalent when it does not, and it ships the packages that build the entire platform, not just the dashboard.

---

## Who It's For

- **Platform and operations teams** running n8n across dev, staging and production with real error budgets
- **Teams that hold an n8n Enterprise licence** and want log streaming, external secrets, projects and SSO configured from one place rather than per instance
- **Operators who stand the whole stack up repeatedly**, on a single host or on Kubernetes, and want it bootstrapped the same way every time
- **Teams running agents and AI workflows** who need to see what the models cost per instance and per workflow

---

## What It Does

### Fleet operations

| Feature | What it solves |
|---|---|
| **Fleet** | Every instance on one page, in five tabs: Health (active workflows, error rate, recent runs), Errors, Load (queue and worker totals), Spend (model cost by instance, workflow and model) and Models (workflows on models that need action). [docs/fleet.md](docs/fleet.md) |
| **Workspaces** | Named scopes over instances, owned by an organization, with an n8n team project per licensed instance behind each one |
| **Events and errors** | Push from n8n's native log streaming on licensed instances, execution polling on Community ones, one feed either way |
| **Workers and queues** | Queue depth, worker readiness, restarts and age per worker, and Redis health for queue-mode instances on Docker or Kubernetes, sampled every 5 s, with `backlog` and `starved` alerts. [docs/workers-and-queues.md](docs/workers-and-queues.md) |
| **Observe** | An OTLP receiver for n8n's traces: node timing per execution, model calls with tokens and cost, silent-failure detection. Instances that cannot export traces are read from execution history on a schedule |
| **Reliability** | Workflows judged against their own history: stopped running, failing more, running hot, keeps failing |
| **Alerts** | Failure incidents with owners, routed to Slack, Discord or a signed webhook |
| **LLM Cost** | Billed spend from provider keys next to spend read from executions, quotas and burn, a price book with overrides, local models marked as local, and the life cycle state of every model in use. [docs/llm-cost.md](docs/llm-cost.md) |
| **Insights and consumption** | Success rates, busiest workflows, error trends, and successful executions counted against an allowance |
| **Workflow management** | List, activate, trigger, import, export, execution history with inline AI root-cause analysis |
| **Workflow promotion** | Dev to staging to prod with a credential-mapping preflight; unmapped credentials block activation |
| **Docker and Kubernetes** | Deploy or adopt n8n on Docker hosts and on registered clusters through the official n8n Helm chart; upgrade, roll back, read per-role health |
| **Backup and restore** | Instance-routed export and import, scheduled workflow backups |

### Enterprise n8n, driven natively

Each instance carries a capability record: edition, plan, SSO state, which licensed endpoints answer, and the scopes of the key n8n Agency holds. Modules take the licensed path or the Community path per instance instead of assuming.

| Feature | What it solves |
|---|---|
| **Mint-on-behalf keys** | n8n Agency mints its own scoped API key over the owner login, so frozen scopes never block a feature |
| **External Secrets** | Configure n8n's provider connections (Infisical, Vault, AWS, Azure, GCP, 1Password as offered) from the dashboard; secrets resolve from the store, never typed twice |
| **Credentials from the vault** | Push a secret from the local store or from Infisical into an instance as an n8n credential; the value is read server-side at push time |
| **Projects** | Link or create the n8n team project behind a workspace, manage members by role, move workflows in |
| **Identity** | OIDC and SAML login plus MFA enforcement per instance |
| **Log streaming** | Register n8n Agency as the push destination and keep events under a retention window |
| **OpenTelemetry** | Point n8n's exporter at a collector during bootstrap |

### The whole platform, packaged

Two self-contained packages stand up licensed n8n in queue mode (main, webhook processor, workers, external JS and Python task runners), Postgres, Redis, Infisical, an OpenTelemetry collector and n8n Agency, then bootstrap the owner, the vault project and identities, register the instance with a scoped key and turn on push events, the vault connection, a workspace project and the OTel exporter.

| Package | Shape | Start here |
|---|---|---|
| [`deploy/enterprise-stack/`](deploy/enterprise-stack/) | Docker Compose, one host | `scripts/gen-env.sh`, `docker compose up -d --build`, `docker compose run --rm stack-bootstrap` |
| [`deploy/enterprise-stack-k8s/`](deploy/enterprise-stack-k8s/) | Helm: the platform chart in this repo plus the official n8n chart | `STACK_DOMAIN=... ./install.sh` |
| [`deploy/local-podman/`](deploy/local-podman/) | Podman on a workstation: n8n Agency, an OTel collector and Jaeger beside an existing n8n | `scripts/gen-env.sh`, `podman compose up -d --build` |

The Kubernetes package keeps n8n on the official chart, so the Kubernetes module here adopts the release and manages it afterwards. The Compose package is the reference shape; Kubernetes is the customer shape; the Podman package is for development and demos.

### Agents and assistant

| Feature | What it solves |
|---|---|
| **Agent fleet** | Managed LangGraph agents over the instances (error triage, health reporting, remediation, incident pipeline) with human-in-the-loop gates |
| **AI assistant** | Chat with context from workflows, executions and errors; Anthropic, OpenAI, OpenRouter or Ollama; function-calling tools against your instances |
| **Code Lab** | Monaco editor with n8n autocompletions, templates, AI generation, send-to-n8n |
| **MCP** | Connect external tools to the assistant per instance; the dashboard's own API is exposed as an MCP server |
| **Harness** | Workspace files, knowledge sources, connectors and agent instructions the agents read |
| **Credential broker** | Agents get credentials through a broker sidecar, never from config files |

### Foundations

- **Sign-in in two modes** (`AGD_AUTH_MODE`): `edge` trusts a proxy or the admin bearer, and `local` adds accounts with password login. `cloud` (signup, social sign-in, several organizations per user) is not supported in this release. OIDC and SAML single sign-on per organization, TOTP MFA, org roles and per-workspace roles, API keys with scopes, per-organization ingest tokens. [docs/sign-in.md](docs/sign-in.md)
- **Feature switches and profiles**: one installation shows only the surfaces its operator wants (Agency, MSP, Enterprise platform team, Builder, Everything). [docs/features-and-profiles.md](docs/features-and-profiles.md)
- **Secrets**: encrypted store with `$VAR` references everywhere, Infisical hydration at boot, an Infisical browser in the Secrets view.
- **Modules**: every backend surface is a module; community and bundled modules install at runtime under a contract version, in-process, in a subprocess or in a container.
- A versioned public API with API-key auth, an internal message bus, themes.

---

## Quick Start

### Docker or Podman

```bash
git clone git@github.com:joelemieux66/n8n-agency.git
cd n8n-agency
cp .env.example .env        # set POSTGRES_PASSWORD
docker compose up -d --build       # or: podman compose up -d --build
```

Open `http://localhost:3000`. The setup wizard connects the first instance. The bundled compose brings up Postgres and sets `DATABASE_URL` for you.

The same file runs on Docker and on Podman (`podman compose` with the `docker-compose` provider).

The Containers view is opt-in since 2026-11-24. `docker-compose.yml` does not mount the container engine socket; the overlay `docker-compose.docker-socket.yml` does:

```bash
docker compose -f docker-compose.yml -f docker-compose.docker-socket.yml up -d --build
```

With the socket the dashboard can manage every container on the host, which is root on that host. Without it the Containers view reads "Docker is not connected" and everything else works. The overlay mounts `/var/run/docker.sock`, which a Podman machine also provides; set `DOCKER_SOCK` where the socket lives elsewhere, for example rootless Podman on Linux (`podman info --format '{{.Host.RemoteSocket.Path}}'`).

The dashboard is published on `127.0.0.1` only. Set `AGD_BIND_ADDR=0.0.0.0` only once sign-in is on. An n8n on another host that posts to the dashboard (the error webhook, push events, OTLP) needs that setting, or a proxy in front. Without `AGD_AUTH_MODE` the dashboard runs in `edge` mode with no accounts: put it behind a proxy that authenticates, or set `AGD_AUTH_MODE=local` and create the owner at `/login`.

### Bare metal

Python 3.11 or newer and a PostgreSQL you point `DATABASE_URL` at. There is no SQLite fallback.

```bash
git clone git@github.com:joelemieux66/n8n-agency.git
cd n8n-agency
pip install .               # extras: '.[assistant,langgraph,s3,modules,youtube,slack]' is what the image has
cp .env.example .env        # set DATABASE_URL and AGD_AUTH_MODE=local
python -m uvicorn backend.main:app --host 0.0.0.0 --port 3000 --no-access-log
```

With no `AGD_AUTH_MODE` the app runs edge mode and refuses to start until `.env` sets `AGD_REQUIRE_AUTH=true` or, for a port only you can reach, `AGD_ALLOW_OPEN_EDGE=true`.

### Full platform

See the two packages above. Both are idempotent: re-running the bootstrap skips finished steps, and re-running it after an n8n licence lands re-mints the key with the Enterprise scopes and turns on the licensed features.

---

## Connecting n8n

- **Licensed instance:** add it with an owner login. n8n Agency mints its own key, reads the capability record and offers push events, vault, projects and identity on the instance row.
- **Community instance:** add it with an API key. Events come from execution polling. For immediate failure push, import `backend/n8n_workflows/global-error-handler.json` into the instance, point its HTTP Request node at `http://<dashboard>:3000/api/errors/webhook`, and set it as the error workflow.
- **n8n Cloud instance:** add it with an API key. Cloud cannot export traces, so name the instance in `AGD_LLM_PULL_INSTANCES` and n8n Agency reads model usage from its execution history every five minutes. Token counts from Cloud are n8n's estimate and are labelled as such.

---

## Configuration

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | none | **Required.** PostgreSQL connection string, for example `postgresql://agd:pass@postgres:5432/agd` |
| `POSTGRES_PASSWORD` | none | Password for the bundled `postgres` service; must agree with `DATABASE_URL` |
| `SECRET_KEY` | generated | Master key for encrypting stored secrets. Generated on first run and written to `data/.secret_key` (mode 600); set it explicitly to keep key management outside the data volume. `cloud` mode refuses to start without it; the other modes warn at every start while the file key is in use |
| `PORT` | `3000` | Dashboard port on the host. A number only; the address is `AGD_BIND_ADDR` |
| `DOCKER_SOCK` | `/var/run/docker.sock` | Container engine socket the overlay `docker-compose.docker-socket.yml` mounts for the Containers view, Docker or Podman. Not mounted without the overlay |
| `DOCKER_GID` | `0` | Group that owns the engine socket inside the container, added to the app user. Matters only with the socket overlay. `0` fits Podman. Docker Engine on Linux: `stat -c %g /var/run/docker.sock` |
| `AGD_UID`, `AGD_GID` | `10001` | User and group the bundled compose runs the dashboard as. `0` and `0` run it as root. See [docs/upgrading.md](docs/upgrading.md) before upgrading an older install |
| `AGD_BIND_ADDR` | `127.0.0.1` | Host address the bundled compose publishes the dashboard on. `0.0.0.0` exposes it to the network |
| `AGD_AUTH_MODE` | `edge` | `edge` or `local`. `cloud` is not supported in this release and refuses to start. See [docs/sign-in.md](docs/sign-in.md) |
| `AGD_REQUIRE_AUTH` | `false` | Edge mode: require an edge identity header or the admin bearer on every `/api/*` request (ingest and auth paths excepted) and on `/ws`; the platform packages set it |
| `AGD_ALLOW_OPEN_EDGE` | `false` | Edge mode with `AGD_REQUIRE_AUTH=false` refuses to start unless this is `true`. Every caller that reaches the port is then an operator. The bundled compose sets it because it publishes on `127.0.0.1` |
| `AGD_ADMIN_TOKEN` | none | Bearer accepted as admin; the bootstrap and `verify.sh` use it |
| `AGD_PUBLIC_URL` | none | The URL browsers and n8n use to reach the dashboard. Its origin is the only allowed CORS origin besides `AGD_CORS_EXTRA_ORIGINS` |
| `AGD_TLS_VERIFY` | `true` | Verify TLS when talking to n8n instances; off for internal CAs |
| `AGD_OTEL_ENABLED`, `AGD_OTEL_TOKEN` | `false`, none | Turn on the OTLP receiver behind Observe and set the bearer exporters send |
| `AGD_SECRET_ENV_ALLOW` | none | Comma-separated environment names a `$NAME` reference may resolve although they look like process configuration (`AGD_`, `AWS_`, `POSTGRES_` and similar). See [docs/security.md](docs/security.md) |
| `AGD_WEBHOOK_TOKEN` | none | Shared token for the error and message ingest webhooks. Without it they refuse every call that carries no per-org ingest token. Set the same value as `AGD_WEBHOOK_TOKEN` in n8n's environment |
| `AGD_OPEN_INGEST` | `false` | `true` accepts webhook and OTLP ingest without a token when no install token is set. For a trusted network only; ignored in `cloud` mode |
| `AGD_N8N_EVENTS_RETENTION_DAYS` | `30` | Prune pushed and polled n8n events older than this; `0` disables |
| `AGD_QUEUE_TICK_SEC` | `5` | Sampling interval of the Workers collector |
| `AGD_QUEUE_SAMPLES_RETENTION_DAYS` | `7` | How long queue and worker samples are kept |
| `AGD_LLM_PULL_INSTANCES` | none | Instance names or ids whose model usage is read from execution history on a schedule, for instances that export no traces (n8n Cloud) |
| `AGD_EMAIL_PROVIDER` | `none` | `none`, `smtp` or `resend`; used for invites, verification and password reset in `local` and `cloud` mode |
| `INFISICAL_HOST` | none | Infisical URL to hydrate secrets from at boot |
| `INFISICAL_MACHINE_IDENTITY_CLIENT_ID` / `_SECRET` | none | Universal-auth identity for that hydrate; `INFISICAL_TOKEN` is the static-token alternative |
| `INFISICAL_PROJECT_ID`, `INFISICAL_ENV`, `INFISICAL_PATH` | none, `prod`, `/` | Which project, environment and folder to read. Only that one folder is read at boot |

This is the short list. Every setting with its default is in `backend/config.py`; the feature pages name the ones that belong to them.

The instance list and the secret store live in PostgreSQL with everything else (accounts, organizations, workspaces, everything measured); each key is stored as a Fernet-encrypted value. Back up the database together with the encryption key (`SECRET_KEY`, or `data/.secret_key`); without the key encrypted values are unrecoverable.

---

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                    Frontend (vanilla JS, no build)            │
│  Overview · Fleet · Workflows · Errors · Workers · Observe ·  │
│  LLM Cost · Containers · Agents · Code Lab · Settings         │
├──────────────────────────────────────────────────────────────┤
│  FastAPI backend, modules auto-discovered from backend/modules │
│                                                                │
│  sign-in      backend/auth: sessions, orgs, OIDC, SAML, MFA,   │
│               API keys, ingest tokens · features (profiles)    │
│  fleet        n8n_proxy · n8n_events · errors · health ·       │
│               insights · n8n_promote · workspaces · webhooks · │
│               backups                                          │
│  operate      queues · observability · reliability · alerts ·  │
│               llm_cost                                         │
│  enterprise   n8n_vault · n8n_projects · n8n_identity ·        │
│               n8n_credentials  (capability record + session)   │
│  runtimes     docker_mgr · k8s_mgr                             │
│  agents       langgraph_agent · agents · assistant ·           │
│               agent_chat · dashboard_mcp · knowledge · vault   │
│  platform     admin · public_api · notifications · messages ·  │
│               modules · notes · themes · telemetry             │
├──────────────────────────────────────────────────────────────┤
│  PostgreSQL (asyncpg, migrations 000 to 026) ·                 │
│  instances + secrets as rows · Infisical hydrate · audit sink  │
├──────────────────────────────────────────────────────────────┤
│  n8n instances on Docker hosts, Kubernetes clusters, n8n Cloud │
│  or anywhere reachable · LangGraph agents · MCP servers        │
└──────────────────────────────────────────────────────────────┘
```

**Stack:** Python 3.11+ · FastAPI · httpx · PostgreSQL (asyncpg) · vanilla JS ES modules · Docker · Helm

---

## Documentation

| Doc | Purpose |
|---|---|
| [docs/index.md](docs/index.md) | Full documentation index |
| [docs/quickstart.md](docs/quickstart.md) | From `docker compose up` to the first n8n connection |
| [docs/architecture.md](docs/architecture.md) | Request lifecycle, module boundaries, sign-in, background loops |
| [docs/modules.md](docs/modules.md) | Per-module backend reference |
| [docs/api-reference.md](docs/api-reference.md) | Curated HTTP API reference |
| [docs/database-schema.md](docs/database-schema.md) | PostgreSQL tables and JSON file stores |
| **Operating a fleet** | |
| [docs/fleet.md](docs/fleet.md) | The Fleet view: Health, Errors, Load, Spend, Models |
| [docs/workers-and-queues.md](docs/workers-and-queues.md) | Workers view, sources, thresholds, alerts |
| [docs/observe-and-reliability.md](docs/observe-and-reliability.md) | Traces, silent failures, the scheduled pull, Reliability, Alerts |
| [docs/llm-cost.md](docs/llm-cost.md) | Spend sources, billed and read spend, price book, local models |
| [docs/sign-in.md](docs/sign-in.md) | Auth modes, organizations, SSO, MFA, API keys, ingest tokens |
| [docs/features-and-profiles.md](docs/features-and-profiles.md) | Feature switches and the five profiles |
| **Enterprise n8n** | |
| [docs/n8n-capabilities.md](docs/n8n-capabilities.md) | Capability record, licensed features, key scopes, mint-on-behalf |
| [docs/n8n-session-transport.md](docs/n8n-session-transport.md) | Owner-session transport, External Secrets from the dashboard |
| [docs/workspace-projects.md](docs/workspace-projects.md) | Workspace to n8n project mapping |
| [docs/n8n-identity.md](docs/n8n-identity.md) | OIDC, SAML and MFA on licensed n8n |
| [docs/n8n-ai-assistant.md](docs/n8n-ai-assistant.md) | n8n's AI Assistant with a sandbox and web search on a deployed instance |
| **Platform packages** | |
| [deploy/enterprise-stack/README.md](deploy/enterprise-stack/README.md) | Full platform on Docker Compose |
| [deploy/enterprise-stack-k8s/README.md](deploy/enterprise-stack-k8s/README.md) | Full platform on Kubernetes |
| [deploy/local-podman/README.md](deploy/local-podman/README.md) | Development stack on Podman |
| [docs/specs/2026-09-20-enterprise-stack-compose.md](docs/specs/2026-09-20-enterprise-stack-compose.md) | Service map, env contract, bootstrap sequence, decisions |
| [docs/specs/2026-09-20-enterprise-stack-k8s.md](docs/specs/2026-09-20-enterprise-stack-k8s.md) | Two-release shape, adoption, production overrides |
| **Operations** | |
| [docs/security.md](docs/security.md) | Encryption, key management, auth posture |
| [docs/backup-restore.md](docs/backup-restore.md) | Data volume and `.secret_key` recovery |
| [docs/upgrading.md](docs/upgrading.md) | Version policy, breaking-change runbook |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Common failure modes and fixes |
| [docs/integrations-knowledge.md](docs/integrations-knowledge.md) | Knowledge sources, Second Brain, MCP in and out |
| [docs/contributing.md](docs/contributing.md) | Dev setup, tests, conventions |

Roadmap: [ROADMAP.md](ROADMAP.md). Changes: [CHANGELOG.md](CHANGELOG.md).

---

## License

Source-available under the [Sustainable Use License](LICENSE), the licence n8n itself uses. Free for internal business, personal and non-commercial use; not for resale or as a hosted service to third parties without a commercial licence. Plain-English answers in [LICENSE-FAQ.md](LICENSE-FAQ.md); commercial licensing through the maintainer.
