Last updated: 2026-11-22

# Workers and queues

Workers (sidebar) shows queue depth, worker readiness and Redis health for every queue-mode n8n instance in the current workspace. It is read-only: nothing here writes to n8n or to Redis. An instance that is not in queue mode has no card; with none in queue mode the view says so.

Two rules hold everywhere: every count carries the source it was read from, and a value that was not read shows as `unknown` or `--`, never as zero.

## Turning it on

The view, the Overview widget and `/api/queues` belong to the Workers feature (`queues`) under Settings > Features. See `features-and-profiles.md`. Reading needs the viewer role. Refresh and saving thresholds need the operator role.

An instance appears when its topology mode is `queue`. A collector samples each one every `AGD_QUEUE_TICK_SEC` seconds, stores the rows, judges the alert conditions, and pushes the card to open browsers over the websocket. One process holds the collector lock, so several app replicas do not sample twice.

## The three sources

| Source | Chip | What it reads | Needs |
|---|---|---|---|
| n8n metrics | `metrics` | `GET <instance url>/metrics` on the main: waiting, active, completed, failed | `N8N_METRICS=true` and `N8N_METRICS_INCLUDE_QUEUE_METRICS=true` on the main. Managed bundles and releases get both on their next redeploy |
| Redis | `redis` | The Bull keys `<prefix>:jobs:*` (waiting, active, delayed, failed, completed), plus `PING` and `INFO` | A Redis host the app can reach, with the password reference and TLS flag from the topology |
| Worker health | `worker` | One row per worker and webhook process | Depends on the runtime, below |

Each chip is green when the source answered and red with the error as its tooltip when it did not. **Diagnose** lists each source with its error and the fix. **Refresh** samples all three now.

Where the number on the card comes from:

| Count | Preferred source | Fallback |
|---|---|---|
| Waiting, Active | Redis | n8n metrics |
| Delayed | Redis | none |
| Failed, Completed | n8n metrics | none |

Redis is preferred for waiting and active because the main refreshes its gauges on an interval (`N8N_METRICS_QUEUE_METRICS_INTERVAL`, 20 s by default in n8n) and lags a burst. Failed and Completed are counters since the main started, marked `*` on the card.

How Redis is found: `queue.redis_host` on the instance record if set (the "Redis host override" field), else the topology's external host, else the running Redis container of the Docker bundle or compose project. On Kubernetes, a bare Service name is also tried as `<name>.<namespace>.svc.cluster.local`.

How worker rows are built:

| Runtime | Method | Latency |
|---|---|---|
| Docker bundle or compose project | Calls each worker and webhook container's `/healthz` and `/healthz/readiness` on port 5678 and times the reply | measured, in ms |
| Kubernetes release | Lists the release's worker and webhook pods. Up is pod phase `Running`, Ready is the pod's Ready condition. Desired comes from the worker Deployment. No request reaches the pods | not measured |
| External instance | Not read. Worker health ports are not reachable from the app | none |

When one namespace holds several n8n releases, only pods labelled with this instance's release are counted.

## Reading a card

| Element | Meaning |
|---|---|
| `workers N/M ready` | Ready worker processes over desired. On Kubernetes, desired is the Deployment's replica count. Elsewhere it is the number of worker members listed. Green when all are ready, amber when some, red when none |
| Waiting, Active, Delayed, Failed, Completed | Queue counts, each with its source tag underneath |
| Queue chart | Waiting and active over the chart window, with gaps where samples are missing, and the peak |
| Pool chart | Worker processes listed (dashed line) and ready (filled) over the window. Drawn only when worker rows exist |
| Workers table | Member, role, up, ready, latency, restarts, age, note |
| Redis panel | Memory used (of `maxmemory` if set), connected clients, evicted keys, ping in ms, key prefix, server version and host |
| Thresholds | Per-instance alert thresholds and the Redis host override |
| Open in n8n | Link to n8n's own Settings > Workers page, shown when the instance's capability probe reports a license |

**Restarts** and **Age** come from the Kubernetes pod list (restart count and start time, migration 022). Docker rows show `--` for both. A restart count above zero is amber.

**Not measured** in the Latency column means the runtime reports pod state from the cluster and never calls the worker, so there is no timed request. It is not a failed probe. Docker rows show a real figure.

## Chart window

One window is shared by the Workers view, the Overview widget and Fleet > Load. It is stored in the browser's localStorage, defaults to 1 hour, and ranges from 15 minutes to 7 days.

- Presets: 15 min, 30 min, 1, 2, 4, 6, 8, 12, 24 hours, 7 days.
- The hours box on the Workers view takes any whole number from 1 to 168. A typed value shows as an extra option in the dropdowns.
- A window with more than 2000 stored samples is downsampled into time buckets, keeping the maximum per bucket.

## Alerts

Both conditions are judged on every tick over stored samples and must hold for the whole duration, so one sample never opens an incident. They resolve on their own when the condition stops holding. Incidents are raised through Alerts with kind `queue` and follow its routing (see `observe-and-reliability.md`).

| Alert | Severity | Condition | Defaults |
|---|---|---|---|
| `backlog` | medium | Waiting at or above "Backlog jobs" on every sample for "Backlog for (s)" | 50 jobs, 300 s |
| `starved` | high | Waiting above 0 and active equal to 0 on every sample for "Starved for (s)", while at least one worker was ready on every tick | 120 s |

`starved` cannot fire without worker rows, so it never fires for an external instance. Thresholds are per instance, must be positive, and each save is written to the audit log. An open alert turns the card border red and lists the alert on the card.

## Overview widget

The Overview has a Workers card for the selected instance only: the `workers N/M ready` pill, Waiting, Active, Failed, an alert count, and the same two charts with its own window dropdown. It reloads every 5 seconds. It hides itself when the selected instance is not in queue mode, and it is removed when the Workers feature is off. A Main dashboard saved before the widget existed gets it added once.

## Settings

| Setting | Default | Effect |
|---|---|---|
| `AGD_QUEUE_TICK_SEC` | `5` | Seconds between samples. Floor 1 |
| `AGD_QUEUE_SAMPLES_RETENTION_DAYS` | `7` | Days of raw samples kept in `queue_samples` and `worker_samples`. Pruned hourly. Floor 1 |
| `queue.thresholds` (per instance) | 50, 300, 120 | `backlog_min`, `backlog_sustained_sec`, `starved_sustained_sec` |
| `queue.redis_host`, `queue.redis_port` (per instance) | none | A Redis the app can reach, when the topology's own is not reachable. The topology's Redis password is sent to it only when an installation administrator saved the override |
| `queue.metrics_prefix` (per instance) | `n8n_` | Match a non-default `N8N_METRICS_PREFIX`. API only |
| `queue.bull_prefix` (per instance) | topology prefix, else `bull` | Match a non-default `QUEUE_BULL_PREFIX`. API only |

Per-instance values are set with `PUT /api/queues/instances/{id}/config`. At a 5 s tick, seven days is about 120,000 rows per instance per source.

## Limits

- Each source has a 5 s timeout. A source that fails is not retried for 60 s and reports its last failure in between, so the card can lag a recovery by up to a minute. Refresh retries at once.
- Counts from n8n metrics only move as often as the main refreshes them.
- Multi-main: n8n publishes queue metrics from a single main, so only the Redis path is reliable there.
- A private Redis inside a Kubernetes release is not sampled unless `queue.redis_host` points at a reachable address. Port-forwarding is not built.
- Latency for Kubernetes workers is not built. A health ping through the API server's pod proxy is specified and held (`specs/2026-11-22-k8s-worker-health-ping.md`).
- The Kubernetes worker path was built on 2026-11-21 and the commit records it as not yet verified on a cluster.
- Running jobs, concurrency, version and uptime per worker (n8n's licensed Workers view) are not read. Only the link is offered.
- No alerts for an unready worker or for Redis memory pressure. Only `backlog` and `starved` exist.
- CPU and memory per worker are not read.
- Task-runner sidecars are not sampled.
- No Prometheus or Grafana export of the stored samples.
