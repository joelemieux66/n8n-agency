# Spec: n8n deployment topology and Kubernetes as a second deploy target

Status: IMPLEMENTED 2026-09-07 (phases 0 through 5 landed the same day; phase 6a, remote Docker hosts over SSH or TLS, landed 2026-09-07 in `docker_mgr/hosts.py`, `tunnels.py`, and the host-aware client; the rest of phase 6 remains later work; open decisions in section 9 still stand). Phase 0 landed 2026-09-07 (`backend/n8n_topology.py`, `docker_mgr/topology_probe.py`, instance record fields, `GET /api/n8n/instances/{id}/topology`, Settings summary line). Phase 1 landed 2026-09-07 (builder on `env_for`, per-worker runners, healthchecks with the deployer waiting on healthy, postgres 18 for new instances with `pg_image` pinned per instance, redis volume, Advanced fields). Phase 2 landed 2026-09-07 (secrets to the store with one-time migration, external Postgres and Redis on the form, `show_when` and `secret` template fields). Phase 3 landed 2026-09-07 (`backend/modules/k8s_mgr/`: cluster registry, values generator with golden tests against chart 1.11.0, helm/kubectl driver, deployer on the shared SSE channel, `/api/k8s/*`, Settings > Targets, deploy target selector; helm, kubectl, aws pinned in the image; `kind` job in CI; `docs/runbooks/eks-validation.md`). Phase 4 landed 2026-09-07 (adopt: `k8s_mgr/adopt.py` for Helm releases, compose projects in `docker_mgr/topology_probe.py`, Adopt in Settings > Targets; chart schema validation in the golden tests after the kind job caught `webhookProcessor.replicaCount: 0`). Phase 5 landed 2026-09-07 (webhook processors behind a Caddy proxy on Docker, `templates.caddyfile`; per-role health in `health/roles.py` and `GET /api/n8n/instances/{id}/health`, chips in Settings and the dashboard). Open: the task-runner allowlist ConfigMap on Kubernetes. The k3s lab VM exists since 2026-09-07 (pve3 VM 102, cluster `k3s-lab` in the playground); its first real release surfaced and fixed two bugs (stderr in parsed tool output, Secure cookie over http). Decision 2026-09-07 (The maintainer): **AWS first, as a supported target, not as our own environment.** Kubernetes is the first runtime after the topology model, with EKS support built in and verified without an AWS account (section 4.7.2). The Docker-side webhook split and health follow it.
Date: 2026-09-07
Owner: The maintainer
Scope: `M:\Code\agdenterprise-v2`.
Reference material, all in `n8n-io/n8n-hosting` (read 2026-09-07):

- `charts/n8n/`: the official Helm chart (Chart 1.11.0, `kubeVersion >= 1.25`, OCI `oci://ghcr.io/n8n-io/n8n-helm-chart/n8n`), its `values.yaml`, `templates/`, and `examples/` (`standalone`, `minimal`, `task-runners`, `keda-autoscaling`, `https-ingress`, `mcp-server`, `node-placement`, `production-s3`, `multi-main-queue`). The Kubernetes source of truth.
- `docker-compose/withPostgresAndWorker/`: n8n's own queue-mode compose. Shared env anchor across main and workers, `postgres:18` with `PGDATA` pinned and a non-root DB user, `redis:7-alpine` with a volume, compose healthchecks gating `depends_on`, **one `n8nio/runners` sidecar per worker** pointing at that worker's broker, `QUEUE_HEALTH_CHECK_ACTIVE=true` everywhere. The Docker source of truth for section 4.3.
- `docker-compose/withPostgres/`, `docker-compose/subfolderWithSSL/`, `docker-caddy/`: single-instance variants; Caddy in front with `reverse_proxy n8n:5678 { flush_interval -1 }` and `N8N_PROTOCOL=https` + `WEBHOOK_URL` set to the public host. Confirms Caddy as the proxy choice in 4.5.
- `kubernetes/`: raw manifests (namespace, Postgres, n8n Deployment, PVCs). Tutorial-grade for the cloud-provider guides; not a target for this product, the chart supersedes it.
- `aws-cloudformation/ecs-fargate/`: the reference for what a managed-cloud topology looks like: main, worker, and webhook-processor tiers behind an ALB, RDS PostgreSQL 18.4 or Aurora, ElastiCache Redis, S3 binary data, Secrets Manager for the license, encryption key, DB and Redis credentials, worker autoscaling on CPU and memory plus a queue-backlog custom metric. Multi-main and S3 there need an Enterprise license. Not a deploy target in this spec; its parameter set is the checklist for phase 6.

Stated upstream recommendations that this spec adopts: pin image tags rather than `stable` or `latest`, PostgreSQL 18, Redis 7+, queue mode for anything past a single-user instance.

> The chart is not a different architecture from what the Docker manager already builds. It is the same topology (main, workers, webhook processors, runners sidecar, Postgres, Redis, optional S3) with the operational knobs exposed and the Kubernetes packaging around it. This spec folds the knobs into the product and then reuses the chart itself as the Kubernetes deploy path, so the product never maintains its own manifests.

## 1. Goal

1. **An instance has a topology, not just a URL.** Every managed n8n instance records its runtime (external, Docker bundle, Kubernetes release), its execution mode (standalone or queue), and its component roles (main, workers, webhook processors, runners, database, redis, binary storage). The fleet views, health, promotion, and the agents read that record instead of guessing.
2. **The Docker bundle reaches the chart's operational surface.** Execution tuning, worker concurrency, external Postgres and Redis behind secret references, a webhook processor role with the request split the chart does at the ingress, and per-role health probes.
3. **Kubernetes is a first-class deploy target.** The same n8n template form produces either a Docker bundle or a Helm release of the official chart. Deploy, upgrade, rollback, status, and health work through one operator flow, and the resulting instance is registered like any other.

**Layering (from the 2026-09-07 discussion).** Three layers, kept separate: *substrate* (where compute comes from: AWS, VMware, Proxmox; integrated, never owned), *runtime* (how n8n is packaged and run: Docker host, Kubernetes cluster, ECS, external), and *topology* (what the n8n looks like inside). The product manages topologies on registered runtimes; substrate modules make registering a runtime a one-click step. This spec delivers the topology layer and the Kubernetes runtime; remote Docker hosts, ECS, and substrate blueprints are named in phase 6 so the Targets design leaves room for them.

Non-goals for this spec: multi-main HA (needs an n8n Enterprise license), KEDA and HPA autoscaling (exposed as values passthrough only), S3 binary data on Docker (Kubernetes only, via the chart), and platform adapters for anything other than n8n.

## 2. Vocabulary

- **Runtime.** Where an instance's processes live: `external` (an n8n the operator points us at), `docker` (a bundle the Docker manager owns), `kubernetes` (a Helm release the Kubernetes manager owns).
- **Topology.** The component shape of an instance: mode, roles, counts, storage. Runtime-independent; a Docker bundle and a Helm release with the same topology are the same product object.
- **Role.** One process kind inside a topology: `main`, `worker`, `webhook`, `runners`, `postgres`, `redis`, `proxy`. Roles map to containers in Docker and to Deployments in Kubernetes.
- **Deploy ref.** The runtime-specific handle: `bundle_id` for Docker, `{context, namespace, release}` for Kubernetes.

## 3. Current state (measured 2026-09-07)

| Area | Today | Gap against the chart |
|---|---|---|
| Instance record (`backend/config.py`) | `id, name, url, api_key, color, login_url, owner_email, owner_password, tls_verify, platform`, Fernet-encrypted in `config.json` | no runtime, no topology, no deploy ref |
| n8n template (`docker_mgr/templates.py::_build_n8n`) | main + runners sidecar (external mode, patched stdlib config), private `postgres:16`, `redis:7` + N workers when `workers > 0`, encryption key and DB password persisted in `data/template_state/` | no execution tuning, no worker concurrency, no webhook role, no external DB or Redis, secrets outside the secrets store. **Defect:** workers carry `N8N_RUNNERS_MODE=external` but get no runners sidecar of their own, so a Code node that lands on a worker has no runner to execute it (upstream's compose runs one `n8nio/runners` per worker). Postgres 16 where upstream now pins 18; Redis has no volume; no healthchecks, `depends_on` is start order only |
| Bundle model (`docker_mgr/bundle.py`) | `ContainerSpec(name, config, volumes, depends_on, role primary/service, init, expose_port)`, one primary publishes one host port | no way to publish through a proxy, `healthcheck` field reserved and ignored |
| Deployer (`docker_mgr/deployer.py`) | SSE deploy and recreate, post-deploy hooks, orphan eviction of registered instances | Docker only |
| Health (`backend/modules/health`) | endpoint polling by URL | no role awareness, no n8n `/healthz/readiness`, workers invisible |
| Platform adapters (`backend/adapters/base.py`) | `PlatformAdapter` ABC, phase 0, zero concrete adapters | orthogonal axis (workflow platform), not a deploy target; left alone |
| Chart values relevant here | `queueMode.workerReplicaCount/workerConcurrency`, `webhookProcessor.enabled/replicaCount/disableProductionWebhooksOnMainProcess`, `taskRunners.*`, `executions.*`, `database.useExternal/passwordSecret/ssl`, `redis.useExternal/passwordSecret/prefix/tls`, `secretRefs.existingSecret`, `probes.*`, `ingress.*`, `persistence`, `s3.*`, `hpa`, `keda`, `multiMain`, `license` | |

The chart already matches two decisions this repo made independently: task runners in external mode with the `n8nio/runners` sidecar pinned to the n8n tag, and Postgres as the default store. Our stdlib-allowlist patch for the Python runner has a chart equivalent (`taskRunners.customConfig` ConfigMap), so it carries over.

## 4. Design

### 4.1 Topology model (phase 0)

A new module-free file, `backend/n8n_topology.py`, owns the dataclasses and the two derivations. It has no Docker or Kubernetes imports; both managers depend on it.

```python
@dataclass(frozen=True)
class Topology:
    mode: str = "standalone"            # standalone | queue
    workers: int = 0
    worker_concurrency: int = 10
    webhook_processors: int = 0
    runners: bool = True
    database: DatabaseRef = DatabaseRef()   # kind: private | external | sqlite
    redis: RedisRef = RedisRef()            # kind: private | external | none
    binary_data: str = "filesystem"         # filesystem | s3 (kubernetes only)
    executions: ExecutionPolicy = ExecutionPolicy()
    version: str = "latest"

@dataclass(frozen=True)
class ExecutionPolicy:
    timeout: int = -1
    timeout_max: int = 3600
    save_on_error: str = "all"
    save_on_success: str = "all"
    save_on_progress: bool = False
    save_manual: bool = True
    prune: bool = True
    prune_max_age_hours: int = 336
    prune_max_count: int = 10000
    concurrency_limit: int = -1
```

`DatabaseRef` and `RedisRef` carry host, port, name, user, `password_ref` (a `$SECRET` reference, never a value), `ssl`, and for Redis `prefix` and `tls`. The instance record gains three fields:

```json
"runtime": "docker",
"topology": { ...Topology as JSON... },
"deploy_ref": { "bundle_id": "n8n:client-a" }
```

Two derivations, both pure functions:

- `env_for(topology, role) -> list[str]`: the n8n environment for one role. This is the single source of the env var mapping (section 4.2) and is what the Docker builder and the Helm values generator both call, so the two runtimes cannot drift.
- `from_bundle(labels, env) -> Topology`: recovers the topology of an existing Docker bundle from its labels and the main container's env, so instances deployed before this spec get a record on first inspect.

External instances get `runtime: "external"` and a topology of `unknown` values; the Instances view shows what it knows and nothing else.

### 4.2 Environment mapping

One table, used by both runtimes. Names are the chart's (`templates/_environment-helpers.tpl`), which are n8n's.

| Topology field | n8n env | Roles |
|---|---|---|
| `mode == queue` | `EXECUTIONS_MODE=queue`, `QUEUE_BULL_REDIS_HOST/PORT/DB/PREFIX`, `QUEUE_BULL_REDIS_PASSWORD` (from ref), `QUEUE_BULL_REDIS_TLS`, `OFFLOAD_MANUAL_EXECUTIONS_TO_WORKERS=true` | main, worker, webhook |
| `worker_concurrency` | worker command `n8n worker --concurrency=N` | worker |
| `webhook_processors > 0` | `N8N_DISABLE_PRODUCTION_MAIN_PROCESS=true` on main; webhook role runs `n8n webhook` | main, webhook |
| `runners` | `N8N_RUNNERS_ENABLED=true`, `N8N_RUNNERS_MODE=external`, `N8N_RUNNERS_BROKER_LISTEN_ADDRESS=0.0.0.0`, `N8N_RUNNERS_AUTH_TOKEN` (from ref), `N8N_NATIVE_PYTHON_RUNNER=true`; sidecar gets `N8N_RUNNERS_TASK_BROKER_URI`, `N8N_RUNNERS_CONFIG_PATH` | main, worker, runners |
| `database` | `DB_TYPE=postgresdb`, `DB_POSTGRESDB_HOST/PORT/DATABASE/USER/SCHEMA`, `DB_POSTGRESDB_PASSWORD` (from ref), `DB_POSTGRESDB_SSL_*` | main, worker, webhook |
| `executions.timeout*` | `EXECUTIONS_TIMEOUT`, `EXECUTIONS_TIMEOUT_MAX` | main, worker |
| `executions.save_*` | `EXECUTIONS_DATA_SAVE_ON_ERROR`, `_ON_SUCCESS`, `_ON_PROGRESS`, `_SAVE_MANUAL_EXECUTIONS` | main, worker |
| `executions.prune*` | `EXECUTIONS_DATA_PRUNE`, `_MAX_AGE`, `_PRUNE_MAX_COUNT`, `_HARD_DELETE_BUFFER`, `_PRUNE_HARD_DELETE_INTERVAL`, `_PRUNE_SOFT_DELETE_INTERVAL` | main |
| `executions.concurrency_limit` | `N8N_CONCURRENCY_PRODUCTION_LIMIT` | main, worker |
| `binary_data` | `N8N_DEFAULT_BINARY_DATA_MODE`, `N8N_AVAILABLE_BINARY_DATA_MODES`, `N8N_EXTERNAL_STORAGE_S3_*` | all (kubernetes only for s3) |
| worker health | `QUEUE_HEALTH_CHECK_ACTIVE=true`, `QUEUE_HEALTH_CHECK_PORT=5678` | worker |
| always | `N8N_ENCRYPTION_KEY` (from ref), `N8N_HOST`, `N8N_PORT`, `N8N_PROTOCOL`, `WEBHOOK_URL`, `GENERIC_TIMEZONE`, `N8N_SECURE_COOKIE` | main, worker, webhook |

Secrets never appear in the topology JSON. Every credential is a `$NAME` reference resolved at deploy time through `config._resolve_secret_ref`, which already checks the environment and then the secrets store.

### 4.3 Template tuning and the upstream compose baseline (phase 1)

`_build_n8n` gains an "Advanced" field group that fills `Topology.executions`, `worker_concurrency`, and `webhook_processors`. Fields are optional with the chart's defaults, so an unchanged form deploys what it deploys today. The builder stops assembling env by hand and calls `env_for(topology, role)`.

The same phase brings the bundle up to n8n's own `withPostgresAndWorker` compose:

- **One runners sidecar per worker** (`runners-worker-N`, `N8N_RUNNERS_TASK_BROKER_URI=http://worker-N:5679`, same token, same patched config volume). This fixes the defect in section 3; today a queue-mode bundle cannot run Code nodes on workers.
- `QUEUE_HEALTH_CHECK_ACTIVE=true` on every n8n role in queue mode (workers gain an HTTP health endpoint; phase 4 consumes it).
- New instances get `postgres:18` with `PGDATA=/var/lib/postgresql/data` pinned. Existing instances keep their major version; a Postgres major upgrade is a separate operation, not a recreate.
- Redis gets a named volume (`agd-n8n-<instance>-redis`).
- Postgres and Redis get `HostConfig.Healthcheck` (`pg_isready`, `redis-cli ping`), and the deployer waits for `healthy` before starting dependents instead of start order alone. This makes the reserved `ContainerSpec.healthcheck` field live one phase early.

### 4.4 External Postgres and Redis, secrets in the store (phase 2)

- `database` select gains `external`; when chosen, host, port, database, user, schema, SSL toggle, and a `password_ref` picker appear (the `secretField` component, same as the vault and feedback flows used).
- `redis` select: `private` (default when `workers > 0`), `external` (host, port, `password_ref`, prefix, TLS).
- The minted encryption key and DB password move out of `data/template_state/` into the secrets store as `$N8N_<INSTANCE>_ENCRYPTION_KEY` and `$N8N_<INSTANCE>_DB_PASSWORD` on first deploy after the change. `template_state` keeps only non-secret state. A one-time migration copies existing values; the old file entries are left in place but no longer read (archive, never delete).
- The runners auth token follows the same path (`$N8N_<INSTANCE>_RUNNERS_TOKEN`).

This is what makes an instance production-shaped: one Postgres can serve several client instances, and rotation goes through the store like every other credential.

### 4.5 Webhook processor role (phase 3)

The chart splits production webhook traffic at the ingress: `/webhook/`, `/webhook-waiting/`, `/form/`, `/form-waiting/`, `/mcp/` go to webhook processors, everything else (including `/webhook-test/` and `/mcp-test/`) to main. A Docker bundle publishes one host port, so the split needs a proxy role:

- `proxy`: `caddy:2-alpine` with a generated Caddyfile in a config volume, the bundle's `expose_port` moves from `main` to `proxy`, `main` and `webhook-N` stay unpublished on the bundle network.
- `webhook-N`: `n8nio/n8n:<tag>` with command `webhook`, same env as main.
- `main` gets `N8N_DISABLE_PRODUCTION_MAIN_PROCESS=true` only when `webhook_processors > 0`.

`ContainerSpec` gains `command` (already possible through `config["Cmd"]`) and nothing else; the proxy is an ordinary service-role spec. `webhook_processors = 0` produces today's bundle with no proxy, so existing instances are untouched until an operator opts in.

### 4.6 Per-role health (phase 4)

- `main` and `webhook`: HTTP `GET /healthz` (liveness) and `GET /healthz/readiness` (readiness, checks the DB connection), the chart's probe paths.
- `worker`: `QUEUE_HEALTH_CHECK_ACTIVE=true` gives workers an HTTP `/healthz` on `QUEUE_HEALTH_CHECK_PORT`; the chart falls back to `pgrep -f 'n8n worker'`, which we use only when the env flag is off (older tags).
- `postgres`, `redis`: Docker health via `pg_isready` and `redis-cli ping`, set as `HostConfig.Healthcheck` on the spec (the reserved `ContainerSpec.healthcheck` field becomes live).
- The health module gains a topology-aware collector: for a `docker` instance it walks the bundle members by role; for `kubernetes` it reads pod readiness per Deployment; for `external` it keeps the URL poll. The fleet-health tile shows a per-role row (main 1/1, workers 2/2, webhook 1/1) instead of one dot.

### 4.7 Kubernetes deploy target (phase 5)

**Shape.** A new built-in module `backend/modules/k8s_mgr/` mirroring `docker_mgr`: `clusters.py` (registry), `values.py` (topology to chart values), `helm.py` (subprocess driver), `deployer.py` (SSE deploy, upgrade, rollback), `router.py`. It shares `n8n_topology.env_for` with the Docker builder, so the env content is identical by construction; the chart wraps it in Deployments, Services, Ingress, PDB, probes, and lifecycle hooks we do not write.

**Cluster registry.** `data/clusters.json` holds `{id, name, context, namespace_prefix, kubeconfig_ref, ingress_class, default_storage_class, cert_issuer}`. `kubeconfig_ref` is a `$SECRET` reference; the kubeconfig text lives in the secrets store and is written to a mode-600 temp file only for the duration of a call. A namespace-scoped ServiceAccount (Role, not ClusterRole) is the documented credential; the module refuses nothing but the docs and the audit line say when a kubeconfig is cluster-admin.

**Driver.** `helm` and `kubectl` binaries pinned in the Dockerfile (`HELM_VERSION`, `KUBECTL_VERSION` build args, checksums verified). `helm.py` runs `helm upgrade --install <release> oci://ghcr.io/n8n-io/n8n-helm-chart/n8n --version <pinned> -n <ns> --create-namespace -f <values>` with `--wait --timeout 10m`, streams stdout lines as SSE steps, and `helm rollback <release> <rev>` for rollback. `kubectl get deploy,pod,ingress -n <ns> -o json` feeds status and health. Both run through `asyncio.create_subprocess_exec` with the scrubbed environment the module worker already uses. A pure-REST client (no binaries) was considered and rejected for v1: the chart's value of not maintaining manifests only holds if Helm renders them.

**Values generation.** `values.py::render(topology, instance, cluster) -> dict`, golden-tested. Mapping:

| Topology | Chart values |
|---|---|
| `mode` | `queueMode.enabled` |
| `workers`, `worker_concurrency` | `queueMode.workerReplicaCount`, `queueMode.workerConcurrency` |
| `webhook_processors` | `webhookProcessor.enabled`, `.replicaCount`, `.disableProductionWebhooksOnMainProcess: true`, `ingress.webhookProcessor.enabled` |
| `runners` | `taskRunners.enabled`, `.authToken.existingSecret`, `.customConfig` (our stdlib-allowlist ConfigMap) |
| `database` | `database.useExternal`, host/port/name/user/schema, `database.passwordSecret`, `database.ssl.*`; `private` is not offered on Kubernetes (the chart does not bundle Postgres); a `standalone` topology with `sqlite` maps to `queueMode.enabled: false` + `persistence.enabled: true` |
| `redis` | `redis.useExternal`, host/port/prefix/tls, `redis.passwordSecret` |
| `executions.*` | `executions.*` one to one |
| `binary_data == s3` | `s3.enabled`, bucket, region, host, `s3.auth.secretAccessKeySecret` |
| instance URL | `secretRefs.env.N8N_HOST/PORT/PROTOCOL`, `webhook.url`, `ingress.enabled`, `ingress.hosts`, `ingress.tls` with `cert-manager` annotation when the cluster has an issuer |
| `version` | `image.tag` (runners tag follows automatically) |
| operator passthrough | a free-form `values_extra` YAML field merged last, for `hpa`, `keda`, `resources`, `nodePlacement`, `multiMain`, `license` |

**Secrets on the cluster.** Before `helm upgrade`, the deployer creates or updates Kubernetes Secrets in the release namespace from the store references: `<release>-core` (`N8N_ENCRYPTION_KEY`, `N8N_HOST`, `N8N_PORT`, `N8N_PROTOCOL`), `<release>-db` (`password`), `<release>-redis` (`password`), `<release>-runners` (`auth-token`), `<release>-s3` when used. `kubectl create secret ... --dry-run=client -o yaml | kubectl apply -f -` keeps it idempotent. The chart references them by name; values files never contain a secret value, so a values file can be shown in the UI and stored under `data/k8s/<release>/values.yaml` for diffing.

**Instance registration.** On a successful `--wait`, the deployer offers to register the instance (`runtime: "kubernetes"`, `deploy_ref: {cluster_id, namespace, release}`, `url` from the ingress host) with the URL prefilled. The n8n API key still comes from the operator: n8n has no unauthenticated route to mint the first key, and the Docker path has the same gap today (a deployed bundle is not auto-registered; `owner_email` and `owner_password` on the record only back the "Open in n8n" login). Closing that gap for both runtimes, by driving n8n's owner setup and API-key creation through its REST session after first boot, is a phase 0 stretch item listed in section 9.

**Operator flow.** Settings gains a Clusters tab (register cluster, test with `kubectl auth can-i`, pick default namespace prefix and ingress class). The Containers view's deploy dialog gains a Target selector: Docker host or a registered cluster. The rest of the n8n form is unchanged; the topology fields are the same object either way. A Kubernetes instance's tile shows release, revision, namespace, per-role pod readiness, and Upgrade, Rollback, Values, and Uninstall (archive: `helm uninstall --keep-history` and the PVCs are left in place).

**Roles and audit.** Every k8s_mgr mutation is `require_role("operator")` and writes an `agd.audit` line with cluster, namespace, release, chart version, and the values diff summary (no secret values). The routes sit behind the same `AGD_REQUIRE_AUTH` posture as `containers`.

### 4.7.1 AWS specifics (EKS is the first cluster)

The driver is cluster-agnostic; EKS adds four things the cluster record and the values generator must handle. Each is a field on the cluster record with a sane default, not a separate code path.

- **Authentication.** EKS kubeconfigs use an exec plugin (`aws eks get-token`), so the kubeconfig alone is not enough. Options: (a) ship the `aws` CLI in the image alongside `helm` and `kubectl` and store an IAM access key pair as secret refs (`$AWS_<CLUSTER>_ACCESS_KEY_ID`, `_SECRET_ACCESS_KEY`), scoped to `eks:DescribeCluster` plus the cluster's access entry; (b) run the dashboard on AWS and use an instance or IRSA role, no keys. Both end as `KUBECONFIG` for the subprocess. v1 ships (a) with (b) as the documented production posture; the cluster record carries `auth: kubeconfig | aws-iam` and `aws_region`.
- **Ingress.** The AWS Load Balancer Controller: `ingress.className: alb` with `alb.ingress.kubernetes.io/scheme`, `/target-type: ip`, `/listen-ports`, `/certificate-arn` (ACM), and `/ssl-redirect`. The cluster record gets `ingress_class` and `cert_arn`; the values generator emits the annotation set for `alb` and the `cert-manager` set otherwise. Session affinity for multi-main is an ALB stickiness annotation, out of scope like multi-main itself.
- **Managed data services.** RDS PostgreSQL 18 as `database.kind: external` with `ssl.enabled: true` and the RDS CA (`ssl.ca` mounted from a Secret); ElastiCache Redis as `redis.kind: external` with `tls: true` (required by ElastiCache in-transit encryption) and auth token as a secret ref. Nothing new in the topology model; this is the first real use of the external kinds from phase 2, which is why phase 2 precedes phase 5.
- **Binary data on S3.** `s3.enabled: true` with `s3.auth.autoDetect: true` and `serviceAccount.awsRoleArn` (IRSA) as the recommended path, or an access key pair as secret refs. Note the chart's `production-s3` example and the ECS template both treat S3 external storage as an Enterprise-licensed feature; the values generator emits it only when the topology asks for it and the docs say so.
- **Secrets on the cluster.** v1 creates Kubernetes Secrets from the store (section 4.7). The AWS-native step, External Secrets Operator reading Secrets Manager, is a documented alternative: the operator sets `secretRefs.existingSecret` and friends to ESO-managed names and the deployer skips its own secret writes (`cluster.secrets: managed | external`).

### 4.7.2 Verifying EKS support without an AWS account

We do not run AWS. EKS support is built and tested here, and validated on a customer's cluster the first time one exists. What that means in practice:

- **The generic driver is exercised for real** against k3s on a Proxmox VM (the fast loop) and against `kind` in CI (`tests/test_k8s_integration.py`, skipped unless `AGD_TEST_KUBECONFIG` is set; the CI job creates a kind cluster and deploys the chart's `standalone` example).
- **The EKS-specific pieces are pure functions with golden tests.** The `alb` annotation set, the ACM certificate wiring, the RDS SSL and CA mount, the ElastiCache TLS flags, the IRSA service-account annotation and `s3.auth.autoDetect`, and the ESO secret-name mode all live in `values.py` and are asserted against golden values files taken from the chart's `examples/production-s3.yaml` and `https-ingress.yaml`.
- **The auth exec path is tested with a fake `aws` on `PATH`** that returns a canned `ExecCredential`; the driver only needs to prove it writes a kubeconfig the exec plugin is invoked from.
- **A customer validation checklist** ships in `docs/runbooks/eks-validation.md`: cluster access entry, ALB controller present, ACM cert ARN, RDS CA bundle, ElastiCache in-transit encryption, IRSA role for S3. The first AWS engagement runs the checklist and the two integration tests against the real cluster; anything that fails there is a bug against this spec, not a new feature.

If an AWS account becomes available later, `deploy/aws/eks-dev/` (Terraform: EKS, ALB controller, RDS, ElastiCache, S3) is the dev cluster and the first substrate blueprint; it is not a prerequisite.

### 4.8 What stays out

- Multi-main (`multiMain.enabled`) requires an n8n Enterprise license; exposed only through `values_extra`.
- HPA and KEDA: passthrough only. The product does not model autoscaling until it models load.
- S3 binary data on Docker: no, the chart's S3 mode is Kubernetes-side; Docker instances use the volume.
- Platform adapters (`backend/adapters`) are untouched; a Kubernetes instance is still an n8n instance.

## 5. Data, schema, config

| Item | Change |
|---|---|
| `config.json` instances | `runtime`, `topology`, `deploy_ref` (phase 0); derived for existing Docker bundles on first inspect |
| Secrets store | `$N8N_<INSTANCE>_ENCRYPTION_KEY`, `_DB_PASSWORD`, `_RUNNERS_TOKEN`, `$KUBECONFIG_<CLUSTER>` |
| `data/template_state/` | stops holding secrets after phase 2; file kept |
| `data/clusters.json` | cluster registry (phase 5) |
| `data/k8s/<release>/values.yaml` | last rendered values, secret-free (phase 5) |
| Dockerfile | `helm` and `kubectl` pinned with checksums (phase 5) |
| Env | `AGD_HELM_CHART_VERSION` (pin, default the tested version), `AGD_K8S_DISABLED=true` to hide the target |
| Routes | `GET /api/instances/{id}/topology`; `GET/POST/DELETE /api/k8s/clusters`, `POST /api/k8s/clusters/{id}/test`, `POST /api/k8s/deploy` (SSE), `POST /api/k8s/releases/{ns}/{release}/{upgrade,rollback}`, `GET /api/k8s/releases/{ns}/{release}` (status, values), `DELETE /api/k8s/releases/{ns}/{release}` |

## 6. Security posture

- Kubeconfigs are secrets: store reference only, temp file per call, mode 600, deleted after. Never logged, never in a values file.
- Helm and kubectl run inside the dashboard container with the scrubbed environment; the only network egress is to the cluster API. `AGD_EGRESS_ALLOW_CIDRS` (already parsed in `backend/net.py`) gets its first consumer here.
- Values files are secret-free by construction; the UI can show and diff them.
- The webhook split proxy publishes one port; main and workers are not reachable from the host network.
- Operator role on every deploy, upgrade, rollback, uninstall; audit line for each.

## 7. Tests

- `tests/test_n8n_topology.py`: `env_for` per role against golden lists; `from_bundle` round-trips a bundle built by `_build_n8n`.
- `tests/test_n8n_template_tuning.py`: advanced fields map to env; defaults produce today's bundle byte for byte.
- `tests/test_n8n_webhook_split.py`: Caddyfile generation, `expose_port` on the proxy, main gets the disable flag only when processors exist.
- `tests/test_k8s_values.py`: golden values files for standalone, queue, queue + webhook, external DB and Redis, S3; no secret value ever appears in rendered values.
- `tests/test_k8s_helm.py`: the driver against a fake `helm`/`kubectl` on `PATH` (argument assertions, SSE step parsing, rollback).
- `tests/test_k8s_integration.py`: skipped unless `AGD_TEST_KUBECONFIG` is set; deploys the standalone example to a k3s namespace and tears it down.

## 8. Phases and estimates

| Phase | Content | Size |
|---|---|---|
| 0 | `n8n_topology.py`, instance record fields, derivation for existing bundles, topology on the instance detail | 1 day |
| 1 | Advanced template fields, builder uses `env_for` | 0.5 day |
| 2 | External Postgres and Redis, secrets to the store, one-time migration | 1 day |
| 3 | Kubernetes manager: cluster registry (kubeconfig and AWS IAM auth), values generator, Helm driver, deployer, Settings > Targets, deploy target selector, tile actions; EKS specifics from 4.7.1 | 5 days |
| 4 | Adopt: derive topology from a running Helm release or compose project and register it (the enterprise door for pipelines that deploy themselves) | 1.5 days |
| 5 | Docker parity tail: webhook processor role with the Caddy split; per-role health and fleet-health rows for both runtimes | 2.5 days |
| 6 | Later: remote Docker hosts as targets (TLS or SSH), ECS driver from the upstream CloudFormation shape, AWS substrate blueprint (Terraform: EKS, RDS, ElastiCache, S3), site agent for segmented networks, autoscaling as a modelled concept, Organizations mapping namespaces to clients | not estimated |

Order (AWS first): 0, 1, 2, then 3. Phase 3 needs the topology model and the secret refs; it does not need the Docker webhook split or health, which is why those moved behind it. Phase 4 lands with 3 or right after, because the first AWS customer conversation is as likely to start with "we already run n8n on EKS" as with a fresh deploy.

**Prerequisite for phase 3:** k3s on a new VM on `pve3` or `pve4` (kubeconfig in Infisical under `agenius-platform`, NetBird-reachable, recorded in `infra-reference.yaml` when built). No AWS account is required; see 4.7.2.

## 9. Open decisions (The maintainer)

1. **Helm binary in the image** versus a pure REST client. Recommendation: binary, pinned; the chart is the whole point. With AWS first the `aws` CLI joins it for the EKS token exec plugin (or the dashboard runs on AWS with a role and needs no keys).
2. **Proxy for the webhook split.** Caddy (auto-TLS if the bundle ever fronts a public host) versus nginx. Recommendation: Caddy.
3. **Test cluster.** k3s on Proxmox for the fast loop and `kind` in CI; EKS specifics verified by golden tests and a customer validation checklist (4.7.2). Decided 2026-09-07: no AWS account of our own. k3s lab provisioned 2026-09-07 (VM 102 on pve3).
4. **Where Kubernetes surfaces in the UI.** A Target selector inside the existing Containers deploy dialog (recommended) versus a separate Clusters view alongside Containers.
5. **Secret naming.** `$N8N_<INSTANCE>_*` as proposed, or a compound typed secret (`$N8N_<INSTANCE>.db_password`) using the existing compound secrets support.
6. **Auto-registration.** Whether phase 0 should also drive n8n's owner setup and first API key after a deploy (both runtimes) so a deployed instance appears in the fleet with no manual step. It uses n8n's internal REST session rather than the public API, so it is version-sensitive; recommendation: yes, behind a per-version probe, with the manual path kept.


## 10. Parked: n8n's instance AI assistant and its sandbox

**Decision 2026-09-07 (The maintainer): parked until n8n ships a firm release.** The feature is young and moving; revisit when the sandbox service leaves `:latest` and n8n stops steering production users elsewhere. Research captured here so it does not need repeating.

n8n's instance AI assistant writes and runs code, and needs a sandbox provider (`N8N_INSTANCE_AI_SANDBOX_ENABLED` is false by default; without a sandbox the workflow-build path is off). Reference: `docs.n8n.io/deploy/host-n8n/configure-n8n/set-up-ai-assistant`, `n8n-io/n8n` `packages/@n8n/config/src/configs/instance-ai.config.ts`, and `n8n-io/n8n-sandbox-service` (read 2026-09-07).

- **The n8n side is only env**, which is why the cheap slice stays cheap: `N8N_INSTANCE_AI_SANDBOX_ENABLED`, `N8N_INSTANCE_AI_SANDBOX_PROVIDER` (`n8n-sandbox` or `daytona`), `N8N_SANDBOX_SERVICE_URL`, `N8N_SANDBOX_SERVICE_API_KEY`; Daytona adds `DAYTONA_API_URL`, `DAYTONA_API_KEY`, `N8N_INSTANCE_AI_SANDBOX_IMAGE` (default `daytonaio/sandbox:0.5.0`) and the auto stop/archive/delete minutes; the model needs `N8N_INSTANCE_AI_MODEL` (default `anthropic/claude-opus-4-8`), `N8N_INSTANCE_AI_MODEL_API_KEY`, optionally `N8N_INSTANCE_AI_MODEL_URL`; search is `INSTANCE_AI_BRAVE_SEARCH_API_KEY` or `N8N_INSTANCE_AI_SEARXNG_URL`.
- **Slice 1 when it unparks:** a topology field `sandbox: none | external | daytona`, mapped in `env_for` with the URL and keys as secret-store `$ref`s. Runtime-independent, so Docker bundles and Helm releases (through `config.extraEnv`) both get it with no new containers.
- **Slice 2, gated:** hosting the sandbox ourselves is three more containers per instance (a one-shot mTLS bootstrapper, `n8nio/n8n-sandbox-service-api`, `n8nio/n8n-sandbox-service-runner-dind`), certificate SANs that must match the service names, 4 GB and 2 vCPU on top of n8n, certs that do not auto-renew, and a runner that is either `privileged: true` or `runtime: sysbox-runc`. With remote Docker hosts in the product, that means placing a root-equivalent container on someone else's machine: explicit consent, not an Advanced checkbox.
- **Slice 3, Kubernetes:** there is an official chart, `n8n-io/n8n-sandbox-service` `charts/n8n-sandbox-service` (0.6.3, appVersion 1.3.2), with an in-cluster DinD runner StatefulSet, cert-manager support, and NetworkPolicies. A second Helm release beside the n8n one, using the deployer and adopt machinery already here.
- **Licensing to confirm before selling it:** the docs list the assistant on self-hosted Community, Registered Community, and Business, with Enterprise needing preview access through a CSM.
