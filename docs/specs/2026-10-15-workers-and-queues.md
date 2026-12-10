# Workers and queues

Status: IMPLEMENTED phase 1 (2026-10-15, `backend/modules/queues/`, migration 020; metric names, Bull keys and worker health ports verified on a disposable queue-mode n8n 2.35.5 stack the same day, the worker path on Docker is covered by tests only since the dashboard ran on the host). Was DRAFT (2026-10-15). Builds on the topology model (`2026-09-07-n8n-topology-and-kubernetes.md`, phase 5 per-role health in `backend/modules/health/`), the enterprise stack packages (`2026-09-20-enterprise-stack-compose.md`, `-k8s.md`) and alert routing (`2026-09-28-alert-routing.md`).
Date: 2026-10-15
Owner: The maintainer
Scope: `~/Developer/agdenterprise`.

## What it is

A core module `backend/modules/queues/` that answers, per queue-mode instance, the three questions the Health chips cannot: **how deep is the queue, are the workers actually taking jobs, and is Redis healthy.** Health today says `worker 2/2` from container or pod state. A worker whose process is up but whose Redis connection dropped, or a queue that has been growing for twenty minutes, both read as green. This module adds the queue layer and the per-worker layer, keeps a short history, and raises alerts through the existing routing.

View: **Workers** (nav under Operate, next to Reliability). Read-only. Nothing here writes to n8n or to Redis.

Standalone instances get one line ("standalone, no queue") and no collector.

## Honesty contract

- **A number carries its source.** Every reading is tagged `source: metrics | redis | worker | n8n`. The UI shows the tag on hover and the evidence card says which path produced it. Two paths disagreeing is shown, not averaged.
- **Unknown is not zero.** An instance where no path answers shows `unknown` with the reason (metrics disabled, Redis unreachable, worker health port closed). A missing sample is a gap in the chart, never a zero.
- **Ready is not working.** A worker row is `ready` from the health probe and `active` only when it has reported a running job or a Redis-visible lock in the last two ticks. Both states are shown side by side.
- **Backlog alerts fire on duration, not on a single sample.** `waiting > threshold` must hold for `BACKLOG_SUSTAINED_SEC` (default 300) before an incident opens, and the recovery needs the same window below it.
- **Read-only Redis.** The direct path issues `PING`, `INFO`, `LLEN`, `ZCARD`, `SCARD` and `CLIENT LIST` only. The client is constructed with no write commands exposed and the test suite asserts the command allowlist.
- **Every threshold lives in `constants.py`** with its reason.
- **Multi-main is out of scope** for the metrics path (n8n only publishes queue metrics from a single main). The Redis path still works; the collector records which path it used.

## Inputs

Three paths per instance, tried in this order, each independent. A path that is not configured is skipped, not retried.

### 1. n8n Prometheus metrics (`source: metrics`)

`GET {main_url}/metrics` on the main. Requires `N8N_METRICS=true` and `N8N_METRICS_INCLUDE_QUEUE_METRICS=true` on the main; refresh follows `N8N_METRICS_QUEUE_METRICS_INTERVAL` (default 20 s). Gauges read:

| Metric | Meaning |
|---|---|
| `n8n_scaling_mode_queue_jobs_waiting` | jobs enqueued, no worker yet |
| `n8n_scaling_mode_queue_jobs_active` | jobs running across all workers |
| `n8n_scaling_mode_queue_jobs_completed` | counter |
| `n8n_scaling_mode_queue_jobs_failed` | counter |

`N8N_METRICS_PREFIX` is honoured from the instance's env (topology `env_for`) or the instance record field `metrics_prefix`. The endpoint is unauthenticated on n8n; the collector only sends the request over the instance's configured URL, so it is subject to the same proxy and TLS posture as every other call. Worker processes serve `/metrics` on `QUEUE_HEALTH_CHECK_PORT` as well as `/healthz` (verified on 2.35.5, 2026-10-15); phase 1 reads only the main's.

Topology change: `env_for(role="main")` emits `N8N_METRICS=true`, `N8N_METRICS_INCLUDE_QUEUE_METRICS=true` when `mode == "queue"`. Same two lines in `deploy/enterprise-stack/compose.yaml` (`n8n-main`) and in the Helm values generator (`config.extraEnv`; the chart has no main-only env, and workers serving `/metrics` on their health port is harmless). Existing bundles pick it up on their next redeploy; the Workers view shows "metrics not enabled, redeploy to enable" until then.

### 2. Redis direct (`source: redis`)

For a topology with `redis.kind != "none"`. Private Redis in a Docker bundle is reached by its bundle member name on the bundle network, on Kubernetes through `kubectl port-forward` for the duration of the sample (reusing `k8s_mgr/helm.py` `run`), on the enterprise stack by `redis:6379` on the `data` network AGD already joins. External Redis uses `RedisRef.host/port/tls` and the password from `password_ref` through the secrets store.

Keys (Bull, n8n's queue name is `jobs`, prefix from `QUEUE_BULL_PREFIX` else `bull`):

| Read | Key |
|---|---|
| waiting | `LLEN {prefix}:jobs:wait` |
| active | `LLEN {prefix}:jobs:active` |
| delayed | `ZCARD {prefix}:jobs:delayed` |
| failed | `ZCARD {prefix}:jobs:failed` |
| completed | `ZCARD {prefix}:jobs:completed` |

Plus `INFO memory`, `INFO clients`, `INFO stats` (`used_memory`, `maxmemory`, `connected_clients`, `evicted_keys`, `rejected_connections`) and `PING` latency. Key names verified on n8n 2.35.5 (2026-10-15): `bull:jobs:wait`, `active`, `delayed`, `failed`, `completed`; `constants.py` carries them in one place.

No new dependency: `redis_probe.py` is a 100-line RESP client over asyncio streams with a command allowlist (`PING`, `INFO`, `LLEN`, `ZCARD`, `SCARD`, `AUTH`, `SELECT`), which is also how the read-only promise is enforced.

### 3. Worker health endpoints (`source: worker`)

Every worker and webhook processor runs with `QUEUE_HEALTH_CHECK_ACTIVE=true` on port 5678 (already the case in `env_for` and both stack packages). Per member: `GET /healthz` (process up) and `GET /healthz/readiness` (DB and Redis connected). Reachability per runtime:

| Runtime | How |
|---|---|
| Docker bundle, compose | container name on the bundle network, AGD must share it (the enterprise stack does; the local bundle path needs the network attached, same as the sandbox probe) |
| Kubernetes | built 2026-11-21: the release's worker and webhook pods from `kubectl get pods` (`k8s_mgr/helm.py` `workloads`), up from the pod phase, ready from the pod's Ready condition (the chart's readiness probe is the worker's own `/healthz/readiness`); desired from the worker Deployment. No port-forward, no request to the pods |
| External | not reachable, row shows `health: unknown`, readiness from the metrics path only |

### 4. Licensed workers view (`source: n8n`, phase 2)

n8n Enterprise ships Settings > Workers: per-worker hostname, version, concurrency, running jobs, uptime, load and memory, served over the owner session as a pubsub request whose answer comes back on the push channel. AGD has the owner-session transport (`backend/n8n_session.py`) but no push-channel reader yet. Capability probe gains `workers_view` (licensed flag), and the Workers view shows an "Open in n8n" deep link on licensed instances in phase 1. Driving the request and reading the push answer is phase 2, once the push reader exists.

## Data model (migration 020)

`queue_samples`: one row per instance per tick.

| Column | Type | Note |
|---|---|---|
| `instance_id` | TEXT | |
| `ts` | BIGINT | UTC seconds, bucketed to `TICK_SEC` |
| `source` | TEXT | metrics, redis |
| `waiting`, `active`, `delayed`, `failed`, `completed` | INTEGER NULL | NULL means not read on this path |
| `redis_json` | TEXT | INFO subset, redis path only |
| `ok` | BOOLEAN | |
| `error` | TEXT | reason when not ok |

Primary key `(instance_id, ts, source)`. Retention `AGD_QUEUE_SAMPLES_RETENTION_DAYS` (default 7), pruned by the collector. 15 s ticks at 7 days is 40k rows per instance per path; fine in Postgres, no rollup table in phase 1.

`worker_samples`: one row per worker member per tick: `instance_id, ts, member, role, healthy, ready, latency_ms, error`. Same retention. Running-job counts land here in phase 2.

Instance record gains `queue: {metrics_prefix, bull_prefix, redis_reachable_as}` so an external instance's operator can set what the topology cannot derive.

## Collector

`backend/modules/queues/collector.py`, `LeaderLoop("queues-collect", 0x51554555, TICK_SEC=15, tick)`. Each tick fans out over queue-mode instances in parallel with a per-instance timeout of 5 s. Each path is a function returning a sample or an error; a failing path never blocks the others. The last sample per instance is also kept in memory for the live endpoint and pushed on the existing WebSocket as `queues.sample` so the view updates without polling.

## Detectors and alerting

Alert kind `queue`, added to `alerts/constants.py KINDS`, raised through `alerts.findings.raise_system` (the path model lifecycle uses for `cost`) and routed by the existing rules (`routing.py` already filters on kind). Four conditions, each an incident keyed `(instance_id, condition)` with open and recovered transitions:

| Condition | Fires when | Default |
|---|---|---|
| `backlog` | `waiting >= BACKLOG_MIN` for `BACKLOG_SUSTAINED_SEC` | 50 jobs, 300 s |
| `starved` | `waiting > 0` and `active == 0` and at least one worker ready, for `STARVED_SUSTAINED_SEC` | 120 s |
| `worker_unready` | a worker member fails readiness for `UNREADY_SUSTAINED_SEC` while its container or pod is up | 60 s |
| `redis_pressure` | `used_memory / maxmemory >= REDIS_MEM_RATIO` or `evicted_keys` increased since the last tick | 0.85 |

`starved` is the finding Health cannot produce and the reason this module exists: workers up, queue growing, nothing moving. Thresholds are per-instance overridable from the view (stored on the instance record under `queue.thresholds`).

## API

Prefix `/api/queues`, viewer read, operator write, workspace-scoped like `reliability`.

| Route | Returns |
|---|---|
| `GET /instances` | one row per queue-mode instance: last sample per path, worker counts (ready, active, desired), open incidents, path availability with reasons |
| `GET /instances/{id}` | the live card: latest samples, per-worker rows, Redis INFO subset, path diagnostics |
| `GET /instances/{id}/series?hours=24` | `queue_samples` for charts, downsampled server-side above 2k points |
| `POST /instances/{id}/sample` | run one tick now (operator); the UI's Refresh |
| `PUT /instances/{id}/config` | per-instance thresholds, `redis_host`, `bull_prefix`, `metrics_prefix` (operator, audited) |
| `GET /instances/{id}/diagnose` | which path works, which does not, and the exact fix (env to set, network to join, secret missing) |

## UI

`frontend/js/views/queues.js`, nav label **Workers**, icon `layers`. One card per queue-mode instance:

- Header: instance name, topology summary line (already produced by `Topology.summary()`), path chips `metrics · redis · workers` in green, grey or red with the reason on hover.
- Numbers row: waiting, active, delayed, failed in the last hour, completed in the last hour. Each number carries its source tag.
- Sparkline: waiting and active over the selected window (1 h, 6 h, 24 h, 7 d), one line each, gaps where samples are missing. Chart rules from the `dataviz` skill, tokens from `base.css`.
- Workers table: member, role, up, ready, latency, last seen; phase 2 adds running jobs, concurrency, version, uptime from the licensed path.
- Redis panel: memory used of max, clients, evictions, ping latency.
- Open incidents for this instance with a link into Alerts.

Settings > Instances gains a `queue` chip on the existing health row: `queue 12 waiting · 8 active` on a healthy instance, red when an incident is open. `healthChips()` in `settings.js` is the hook.

Feature profile: `queues` in `features.py` with `views=("queues",)`, `api_prefixes=("/api/queues",)`, on in the `operate` set beside `reliability`.

## Not built / open

- Push-channel reader for the licensed workers view (phase 2). Without it the per-worker running-job count comes only from the Redis `active` list, which is per queue, not per worker.
- Multi-main instances: the metrics path is unavailable by n8n's design; only the Redis path answers.
- A queue-aware scaling suggestion ("two workers at concurrency 10 sustained 80 % active for 24 h") is a reliability finding, not an alert; it belongs in `reliability/detectors.py` reading `queue_samples` and is not in this spec.
- Grafana or Prometheus export of `queue_samples` is not planned; the OTel collector already scrapes `/metrics` for operators who want it in their own stack.
- The task-runner sidecars have no queue and no health endpoint we read; they stay on the Health chips only.

## Phases

1. Metrics path, Redis path, worker health path, migration 020, collector, API, view, Settings chip, `queue` alert kind with `backlog` and `starved`. Verify the metric names and Bull keys on the lab (n8n 2.37.10) before the constants are final.
2. `worker_unready` and `redis_pressure`, per-instance thresholds, capability `workers_view` and the licensed path once the push reader lands.
3. Kubernetes. Built 2026-11-21, not yet verified on a cluster: the worker path lists pods (see Inputs 3), a bare
   Redis Service name also gets its `<name>.<namespace>.svc.cluster.local` form, `GET .../series` returns `workers`
   (pods listed and ready per tick) and the view draws the pool size under the queue chart, with a 15 min window.
   Still open: port-forward for a Redis the dashboard cannot reach by Service name.
