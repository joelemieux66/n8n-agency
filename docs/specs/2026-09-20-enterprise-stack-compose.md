# Enterprise stack: one Docker Compose package (n8n Enterprise + AGD Enterprise + Infisical + OTel + task runners)

Status: SPEC, 2026-09-20. Test target: a VM on pve06. Kubernetes is the next step and reuses the same service map (section 11).

## 1. Goal

One directory, one `docker compose up`, and an operator has the full licensed n8n platform under management: n8n in queue mode with workers, webhook processors and external task runners (JS + Python), Postgres and Redis, Infisical as the vault n8n and AGD both read from, an OpenTelemetry collector fanning n8n traces into AGD, and AGD Enterprise already registered against the instance with a scoped key, push events, the vault connection and the workspace project. The bootstrap uses only what AGD already exposes (capability record, mint-on-behalf key, log-streaming destination, secret-provider connection, project mapping), so the package is a consumer of the product, not a parallel implementation.

Not a goal: high availability across hosts, S3 binary storage, SSO login enablement. Those are flagged phases or manual steps.

## 2. Target host (pve06)

| Item | Value |
|---|---|
| Node | pve06 (10.99.0.25), storage `data-pve06` lvmthin |
| VM | Ubuntu 24.04 cloud image (same recipe as VM 102), 8 vCPU, 16 GB RAM, 120 GB disk, static IP from the .25 block via Pi-hole, NetBird enrolled. Name `agd-ent-stack`, id next free (103 unless taken). Verify pve06's physical RAM before sizing; pve05 has 16 GB. |
| Runtime | Docker CE + compose v2 from Docker's apt repo. Nothing else on the host. |
| DNS | `*.ent.ageniusdesk.lan` A records on Pi-hole (`dns.hosts` in `pihole.toml`, not `custom.list`) to the VM: `n8n.ent…`, `agd.ent…`, `vault.ent…`. |
| TLS | Caddy with `tls internal` on the LAN (import Caddy's root CA on the workstation). Public exposure later through a Cloudflare Tunnel sidecar, same pattern as stock-intel. n8n gets `N8N_PROTOCOL=https`, `N8N_HOST=n8n.ent…`, `WEBHOOK_URL` matching. |

## 3. Service map

Three compose networks: `edge` (proxy only), `app` (everything that talks HTTP), `data` (Postgres, Redis; no published ports).

| Service | Image | Role | Networks | Depends on |
|---|---|---|---|---|
| `proxy` | `caddy:2` | TLS termination, routes the three hostnames | edge, app | n8n-main, agd, infisical |
| `postgres` | `postgres:17-alpine` | one server, three databases and roles: `n8n`, `agd`, `infisical` | data | |
| `redis-n8n` | `redis:7-alpine` | Bull queue for n8n | data | |
| `redis-infisical` | `redis:7-alpine` | Infisical's own queue | data | |
| `n8n-main` | `n8nio/n8n:2.37.10` | UI, API, scheduler, trigger owner; `EXECUTIONS_MODE=queue`; broker for its runner | app, data | postgres, redis-n8n |
| `n8n-webhook` (x1) | same | `n8n webhook`; production webhooks off the main; main gets `N8N_DISABLE_PRODUCTION_MAIN_PROCESS=true` | app, data | postgres, redis-n8n |
| `n8n-worker` (x2) | same | `n8n worker --concurrency=10`; broker for its runner | app, data | postgres, redis-n8n |
| `runner-main`, `runner-webhook`, `runner-worker-1`, `runner-worker-2` | `n8nio/runners:2.37.10` | external task runners, JS and Python, one per n8n process that executes code; `N8N_RUNNERS_TASK_BROKER_URI=http://<peer>:5679`, shared `N8N_RUNNERS_AUTH_TOKEN` | app | its peer |
| `infisical` | `infisical/infisical:v0.165.10` | vault; own DB + redis | app, data | postgres, redis-infisical |
| `otel-collector` | `otel/opentelemetry-collector-contrib:0.1xx` | OTLP in from n8n (gRPC 4317, HTTP 4318); exports OTLP HTTP to AGD's ingest; batch + memory limiter; one place to add Tempo or Grafana later | app | agd |
| `agd` | `agdenterprise` (built from this repo) | AGD Enterprise; its own Postgres DB; Docker socket mounted for the Containers view | app, data | postgres |
| `stack-init` | `postgres:17-alpine` (one-shot) | creates the three roles and databases from `.env`, exits 0 | data | postgres |
| `stack-bootstrap` | `python:3.12-slim` (one-shot, `scripts/bootstrap.py`) | waits for n8n, AGD and Infisical; runs section 6 | app | n8n-main, agd, infisical |

The n8n role env follows `backend/n8n_topology.env_for` (main / webhook / worker / runners), so the compose file is what the Docker bundle builder would emit for `Topology(mode=queue, workers=2, webhook_processors=1, runners=external)`. The package ships the file by hand first; the builder emits it in phase 2 once the template gains the `stack` services.

Why one Postgres: three DBs on one server is the simplest thing that survives the move to Kubernetes, where each becomes a CNPG cluster or a managed instance. The roles are separate so a leaked n8n DSN reaches nothing else. Redis is split because Infisical and n8n both use Bull-style queues with key prefixes and a shared instance makes a flush during debugging hit the other product.

## 4. Environment contract (`.env`)

Everything an operator has to provide, and nothing else. `.env.example` ships with placeholders; `scripts/gen-env.sh` fills the random ones.

| Variable | Used by | Notes |
|---|---|---|
| `STACK_DOMAIN` | proxy, n8n, agd | `ent.ageniusdesk.lan`; hostnames derive from it |
| `POSTGRES_SUPER_PASSWORD` | postgres, stack-init | superuser, bootstrap only |
| `N8N_DB_PASSWORD`, `AGD_DB_PASSWORD`, `INFISICAL_DB_PASSWORD` | stack-init, each app | per-role |
| `N8N_ENCRYPTION_KEY` | all n8n roles | written literally, never `$(openssl …)` inside `.env` (compose reads it verbatim, and a later `set -a; . .env` would rotate it) |
| `N8N_LICENSE_ACTIVATION_KEY` | n8n-main | the Enterprise key; `N8N_LICENSE_TENANT_ID` if needed; main activates on first boot |
| `N8N_RUNNERS_AUTH_TOKEN` | n8n roles, runners | one shared token |
| `N8N_OWNER_EMAIL`, `N8N_OWNER_PASSWORD` | stack-bootstrap | first-owner setup and the login AGD stores for the session transport |
| `INFISICAL_ENCRYPTION_KEY`, `INFISICAL_AUTH_SECRET` | infisical | 16-byte hex and 32-byte base64 per Infisical docs |
| `INFISICAL_ADMIN_EMAIL`, `INFISICAL_ADMIN_PASSWORD`, `INFISICAL_ORG_NAME` | stack-bootstrap | admin bootstrap (`POST /api/v1/admin/bootstrap` on 0.16x); afterwards everything is machine-identity |
| `AGD_ADMIN_TOKEN`, `AGD_SECRET_KEY` | agd | the in-app gate and the Fernet key for `data/secrets.json` |
| `AGD_LICENSE_KEY` | agd | AGD tier (log_streaming, external_secrets, sso_ldap needed by the bootstrap) |
| `OTEL_EXPORTER_TO` | otel-collector | defaults to `http://agd:3000`; the AGD OTLP ingest path stays whatever the telemetry module serves today |

Rule: after bootstrap the operator-facing secrets live in Infisical (project `platform`, env `prod`, folders `/n8n`, `/agd`), the `.env` keeps only what has to exist before Infisical does (DB passwords, encryption keys, the runner token, the Infisical keys). AGD hydrates its env from Infisical at boot (`infisical_client.hydrate_env`), n8n reads `$secrets.infisical.*` in credentials, so a rotation happens in one place.

## 5. Per-role n8n environment (delta from `env_for`)

- All roles: `DB_TYPE=postgresdb`, `DB_POSTGRESDB_HOST=postgres`, `DB_POSTGRESDB_DATABASE=n8n`, user/password per role env, `EXECUTIONS_MODE=queue`, `QUEUE_BULL_REDIS_HOST=redis-n8n`, `N8N_ENCRYPTION_KEY`, `N8N_RUNNERS_ENABLED=true`, `N8N_RUNNERS_MODE=external`, `N8N_RUNNERS_BROKER_LISTEN_ADDRESS=0.0.0.0`, `N8N_RUNNERS_AUTH_TOKEN`, `N8N_NATIVE_PYTHON_RUNNER=true`, `N8N_LOG_LEVEL=info`, `GENERIC_TIMEZONE=America/New_York`.
- Main only: `N8N_HOST`, `N8N_PROTOCOL=https`, `WEBHOOK_URL=https://n8n.${STACK_DOMAIN}/`, `N8N_PUBLIC_API_DISABLED=false`, `N8N_DISABLE_PRODUCTION_MAIN_PROCESS=true`, `N8N_LICENSE_ACTIVATION_KEY`, OTel: `N8N_OTEL_ENABLED=true` (2.37 native exporter, the same switch lab1 uses), `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318`, `OTEL_SERVICE_NAME=n8n-main`, resource attributes `agd.instance.name=ent-stack`.
- Worker: `QUEUE_HEALTH_CHECK_ACTIVE=true`, `QUEUE_HEALTH_CHECK_PORT=5678`, `OTEL_SERVICE_NAME=n8n-worker-N`; command `worker --concurrency=10`.
- Webhook: command `webhook`; same health check.
- Runners: `N8N_RUNNERS_TASK_BROKER_URI`, `N8N_RUNNERS_AUTH_TOKEN`, `N8N_RUNNERS_MAX_CONCURRENCY=5`, optional `N8N_RUNNERS_CONFIG_PATH` for allowed modules (`runners/config.json` bind-mounted).
- Multi-main (phase 2, `compose.multimain.yaml` override): a second main with `N8N_MULTI_MAIN_SETUP_ENABLED=true` on both, the proxy load-balancing the two; requires the licence flag `multipleMainInstances`, which the capability record reports.

Health: every n8n role answers `/healthz` (main on 5678, worker and webhook on their queue health port); Caddy only routes to a healthy main; `stack-bootstrap` waits on `/healthz/readiness`.

## 6. Bootstrap sequence (`scripts/bootstrap.py`, idempotent, safe to re-run)

IN: `.env`, running services. OUT: a registered, keyed, streaming, vaulted instance in AGD; a state file `data/bootstrap.json` recording ids so re-runs skip done steps.

1. Wait: Postgres ready, `stack-init` exited 0, n8n-main `/healthz/readiness` 200, Infisical `/api/status` 200, AGD `/api/status` 200.
2. n8n owner: `POST /rest/owner/setup {email, firstName, lastName, password}` if `/rest/settings` reports `userManagement.showSetupOnFirstLoad`; otherwise skip.
3. Infisical: admin bootstrap if the instance reports uninitialised; create org `INFISICAL_ORG_NAME`, project `platform`, env `prod`, folders `/n8n` and `/agd`; create machine identity `n8n-ent` (universal auth, project role viewer, scoped to `/n8n`) and `agd-ent` (viewer on `/agd`); store the two client secrets only in `data/bootstrap.json` (mode 600) and in Infisical itself under `/agd` for AGD's hydrate. This is the step the lab1 wiring could not do through the API with a scoped identity; here the admin bootstrap token is available, so it works.
4. AGD: add instance `{name: ent-stack, url: http://n8n-main:5678, login_url: https://n8n.${STACK_DOMAIN}, api_key: <temporary key minted via the owner session>, owner_email, owner_password}`; the add triggers the capability probe.
5. AGD: `POST /api/n8n/instances/{id}/api-key/mint` so the instance key is AGD-minted with the full scope set; the temporary key from step 4 is deleted on n8n.
6. AGD: `PUT /api/n8n/events/instances/{id}/source {event_source: push, callback_url: http://agd:3000, groups: [n8n.workflow, n8n.audit]}`.
7. AGD: `POST /api/n8n/secret-providers/instances/{id} {name: infisical, type: infisical, settings: {siteURL: http://infisical:8080, projectId, environment: prod, secretPath: /n8n, authMethod: universalAuth, clientId, clientSecret: $INFISICAL_N8N_CLIENT_SECRET}}` after promoting the client secret into AGD's store.
8. AGD: workspace `Platform`, move the instance in, `PUT /api/workspaces/{ws}/projects/{id} {create: true}` so the team project exists; no workflows moved.
9. Report: print the URLs, the AGD instance id, the capability summary, and what was skipped because it already existed.

ON FAILURE: each step is guarded by the state file; a failed step leaves earlier ones intact and the script exits non-zero with the step name. Nothing prints a secret.

## 7. Package layout (`deploy/enterprise-stack/` in this repo)

```
compose.yaml                 base stack (section 3)
compose.multimain.yaml       phase 2 override: second main, LB in Caddy
compose.tunnel.yaml          optional cloudflared sidecar
.env.example
caddy/Caddyfile              three hosts, internal CA, health-gated upstreams
otel/collector.yaml          receivers otlp; processors memory_limiter, batch; exporters otlphttp -> agd
runners/config.json          allowed built-in and external modules for the JS runner
scripts/gen-env.sh           fills random secrets into .env from .env.example
scripts/init-db.sh           roles + databases (runs in stack-init)
scripts/bootstrap.py         section 6
scripts/verify.sh            section 9 as a script
README.md                    operator runbook: prerequisites, up, bootstrap, verify, upgrade, backup
```

The AGD image is built from the repo root (`build: ../..`) so the package pins the dashboard to the checkout it ships in.

## 8. Sizing on the pve06 VM (16 GB)

| Service | RAM reservation / limit | Notes |
|---|---|---|
| postgres | 1 / 2 GB | `shared_buffers=512MB`, three DBs |
| redis x2 | 64 / 256 MB each | |
| n8n-main | 1 / 2 GB | |
| n8n-webhook | 512 MB / 1 GB | |
| n8n-worker x2 | 1 / 2 GB each | concurrency 10 |
| runners x4 | 256 / 768 MB each | Python runner is the heavy one |
| infisical | 512 MB / 1 GB | |
| otel-collector | 128 / 512 MB | |
| agd | 512 MB / 1.5 GB | |
| proxy | 64 / 256 MB | |

Total limits about 14.5 GB, reservations about 6.5 GB. Fits 16 GB with headroom for the OS; a 12 GB VM works with one worker.

Volumes: `postgres-data`, `n8n-data` (binary data, `/home/node/.n8n`), `agd-data`, `infisical-data` is DB-only, `caddy-data` (CA + certs). Backups: the VM rides the pve06 vzdump jobs already scheduled (02:00 NAS, 04:30 USB); logical `pg_dumpall` nightly to `/backup` inside `postgres-data` as belt and braces.

## 9. Verification checklist (`scripts/verify.sh`)

1. `docker compose ps` all healthy; `stack-init` and `stack-bootstrap` exited 0.
2. `https://n8n.${STACK_DOMAIN}/healthz` 200; `n8n license:info` in `n8n-main` shows the plan; `/rest/settings` `enterprise` map from AGD's capability record has `logStreaming`, `externalSecrets`, `projects` true.
3. A Code node (JS) and a Python Code node run on a worker: execution succeeds, `docker logs runner-worker-1` shows the task, main's log shows no inline execution.
4. A webhook workflow answers on `n8n-webhook`, not main (`docker logs`).
5. AGD instance row: Enterprise chip, minted key label, `Events · push`, Vault modal lists `infisical` connected with the secret count from `/n8n`, Projects modal shows the `Platform` project.
6. Run a workflow that fails: it reaches AGD's Errors feed through the push path within seconds (`/api/n8n/events` shows `n8n.workflow.failed`).
7. A credential using `={{ $secrets.infisical.SOME_KEY }}` resolves (a workflow that echoes a header through httpbin-style endpoint inside the stack, or the Alpaca pattern from lab1).
8. Traces: AGD telemetry view shows spans from `n8n-main` and `n8n-worker-1`; `otel-collector` metrics endpoint shows accepted spans > 0.
9. Restart the VM: everything comes back without manual steps; the AGD instance key still works; the Infisical connection state is `connected` after reload.

## 10. Rollout phases

- **Phase 0 (this spec's deliverable): compose package on pve06.** Base stack, bootstrap, verify. Estimate 2 days including the VM build (VM through `infra-compute-proxmox-ssh`, package by hand).
- **Phase 1: harden.** Multi-main override tested, S3 binary mode with a MinIO service under a `compose.s3.yaml` override, Cloudflare Tunnel override, nightly `pg_dumpall`, `docker compose` upgrade runbook (n8n image bump with the `n8n` CLI migration check, AGD rebuild). Estimate 2 days.
- **Phase 2: AGD emits it.** `docker_mgr` templates gain a `stack` template so Settings > Containers can deploy the same package to any Docker host AGD manages, with the bootstrap run as a post-deploy hook (the existing `post_deploy_hooks/agd_vault_bootstrap.py` is the pattern). Estimate 3 days.
- **Phase 3: Kubernetes.** Same service map as Helm values through `backend/modules/k8s_mgr/values.py`: n8n main/webhook/worker Deployments plus runner sidecars, CNPG for Postgres, Redis via the Bitnami chart, Infisical's Helm chart, the OTel collector as a DaemonSet or Deployment, AGD as a Deployment with a PVC. The k3s VM 102 on pve03 is the first target; the topology spec (`2026-09-07-n8n-topology-and-kubernetes.md`) already carries the EKS notes.

## 11. Known gotchas carried in

- Compose reads `.env` literally: no command substitution for the encryption key (the n8n-dev fragility).
- n8n freezes API-key scopes at mint; the bootstrap mints through AGD after the licence is active, never before.
- 2.37 names secret-provider connections by `providerKey` and needs `projectIds: []` even for a global connection; the Settings page lists only the named-connection model, the legacy global provider is invisible there.
- The push destination body needs `sendHeaders`, `specifyHeaders: keypair`, `headerParameters`; the receiver must answer 2xx fast or n8n circuit-breaks the destination.
- External runners: each n8n process that executes code needs its own runner peer; a runner pointed at the wrong broker connects and idles.
- Docker socket on `agd` is what makes the Containers view work; drop the mount to run AGD unprivileged and lose that view.
- Pi-hole local DNS goes in `pihole.toml` `dns.hosts`, not `custom.list`.

## 12. Decisions for the maintainer

1. Domain: `ent.ageniusdesk.lan` on the LAN, or public hostnames behind a tunnel from day one.
2. Infisical per stack (this spec) or the package points at the fleet Infisical on LXC 226. Per stack is right for a sellable package; the pve06 test does per stack and leaves 226 alone.
3. n8n image pin: 2.37.10 to match lab1, or 2.38 when it ships with role-mapping rules.
4. Where the Enterprise licence key lives before Infisical exists: `.env` on the VM only, or pulled from LXC 226 at build time by the operator.
5. VM name and id on pve06.
