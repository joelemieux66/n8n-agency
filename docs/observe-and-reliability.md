Last updated: 2026-11-24

# Observe, Reliability and Alerts

Three features that share one pipeline. Observe stores one OpenTelemetry trace per n8n execution and flags runs that reported success with a broken node. Reliability judges each workflow against its own daily history. Alerts turns failures and findings into incidents and delivers them to owners, Slack, Discord or a signed webhook. Each is a feature switch (`observe`, `reliability`, `alerts`); see `features-and-profiles.md`.

## Observe

### Turning it on

Set these on n8n Agency and restart:

| Variable | Default | Meaning |
|---|---|---|
| `AGD_OTEL_ENABLED` | `false` | Receiver on. While off, `POST /api/otel/v1/traces` answers 404. |
| `AGD_OTEL_TOKEN` | empty | Shared ingest token, sent as `Authorization: Bearer` or `x-agd-otel-token`. A per-org ingest token is also accepted. Empty means anyone who can reach the receiver can write spans. |
| `AGD_PUBLIC_URL` | empty | URL n8n uses to reach n8n Agency. When set, Docker bundles and Helm releases deployed from n8n Agency export here on their own. |
| `AGD_OTEL_RETENTION_HOURS` | `168` | Span retention. |
| `AGD_OTEL_MAX_SPANS` | `500000` | Row cap. Pruning runs before each insert. |
| `AGD_OTEL_INGEST_RATE` | `600` | Requests per minute per client IP and token. `0` is off. Over the limit answers 429. |
| `AGD_OTEL_MAX_BODY_BYTES` | `8388608` | Body cap. Larger answers 413. |

An n8n connected by URL needs its own exporter: `N8N_OTEL_ENABLED=true`, `N8N_OTEL_EXPORTER_OTLP_ENDPOINT=<n8n Agency URL>/api/otel`, and `N8N_OTEL_EXPORTER_OTLP_HEADERS=authorization=Bearer <token>`. `OTEL_RESOURCE_ATTRIBUTES=agd.instance.name=<instance name>` is optional; without it the receiver probes the fleet once for the execution and pins the exporter to that instance. With a per-org ingest token, the stamp, the pin and the probe only ever match that org's instances, so two orgs that both name an instance `Production` keep their traces apart; the install-wide `AGD_OTEL_TOKEN` still matches the whole fleet. The receiver takes protobuf or OTLP/JSON, plain or gzip-compressed (`Content-Encoding: gzip`, which an OpenTelemetry Collector's `otlp_http` exporter sends by default); `AGD_OTEL_MAX_BODY_BYTES` caps the decompressed size as well. The ingest path stays open when the `observe` feature is switched off.

An n8n that already exports to its own OpenTelemetry Collector can stay that way: add a second traces pipeline to the collector with an `otlp_http` exporter to `<n8n Agency URL>/api/otel` and the header `x-agd-otel-token: <token>`, The stamp is optional here too: unstamped traces are matched by each n8n's `n8n.instance.id`, learned once per instance. To stamp anyway, set `agd.instance.name` with a `transform` processor keyed on an attribute that differs per n8n, such as `n8n.instance.id` or `host.name`, or a `service.name` you have made unique per n8n. Never key it on the default `service.name`: every n8n reports `service.name=n8n`, so one rule would stamp the whole fleet's traces onto a single instance. The existing backend (Tempo, Grafana) keeps receiving everything.

n8n traces only production executions unless `N8N_OTEL_TRACES_PRODUCTION_ONLY=false` is set. Docker bundles and Helm releases deployed from n8n Agency set it, so manual test runs show in Observe; add it yourself on an n8n connected by URL. A bundle or release deployed before 2026-11-24 picks it up on its next recreate or upgrade.

n8n versions: workflow spans need 2.15, node spans and item counts need 2.16, workflow and execution ids on node spans need 2.44, and `gen_ai.*` token counts need 2.46. Tracing needs no n8n licence; only custom span attributes are a licensed n8n feature.

### Forwarding to an external OTLP backend

Off by default. When `AGD_OTEL_FORWARD_URL` is set, every payload the receiver accepts is also sent to that OTLP/HTTP endpoint (Tempo, Grafana Alloy, an OpenTelemetry collector). The Postgres store is still written, so the detectors and pricing work as before.

| Variable | Default | Meaning |
|---|---|---|
| `AGD_OTEL_FORWARD_URL` | empty | OTLP/HTTP base endpoint, for example `http://tempo:4318`. `/v1/traces` is appended unless the URL already ends with it. No credentials in the URL. |
| `AGD_OTEL_FORWARD_HEADERS` | empty | Comma-separated `name=$SECRET` pairs, for example `authorization=Bearer $TEMPO_TOKEN,x-scope-orgid=$TEMPO_TENANT`. Each value is a secret reference, with one optional scheme word before it. A plain-text value is refused. |
| `AGD_OTEL_FORWARD_TIMEOUT_SEC` | `5` | Timeout of one send. |
| `AGD_OTEL_FORWARD_QUEUE` | `200` | Payloads that may wait. The queue also holds at most 64 MiB. |

These are environment settings, like the rest of Observe, so only whoever runs the installation can change them; there is no write route. Header values are read from the secrets store (or the environment, for a name that is not process configuration) on every send, so a rotated secret is picked up without a restart.

- The payload is forwarded as received (protobuf or OTLP/JSON), before attribution, for every org on the installation.
- The destination passes the egress guard (`backend/net.py`, `AGD_EGRESS_ALLOW_CIDRS`) on every send. Redirects are not followed.
- Ingest never waits. The receiver puts the payload on a bounded queue and answers; one worker sends. A full queue drops the new payload. A send is tried twice at most (a second time after a transport error or a 429, 502, 503 or 504), then counted as failed.
- A payload forwarded by another n8n Agency (header `x-agd-otel-forwarded`) is stored and not forwarded again, so two installs cannot loop.
- `GET /api/otel/status` returns `forward`: `enabled`, `configured`, `queued`, `forwarded`, `failed`, `dropped`, `last_error_at`, `last_success_at`, and `endpoint`, `headers` (names only), `config_error`, `last_error`. In cloud mode the last four go to an installation administrator only. The Observe header shows a Forwarding pill with the same counts. Counters are per process and reset on restart. A new error text is also logged once.
- Rebuilt traces (backfill and the scheduled pull) are not forwarded.

### The view

- **Header and metrics strip (24 h)**: receiver on or off, span counts for the active instance and the rest of the workspace, executions and throughput per hour, error rate, silent failures, average run time, p50 and p95 latency, LLM spend. Each card carries a tag, `n8n` or `traces`, for the source of its number; hover it for the detail. Spend is an estimate from the price book; see `llm-cost.md`.
- **Trace list and waterfall**: one trace per execution. A `silent` pill marks a run that finished green with a failed or low-output node.

Reads follow the workspace switcher and default to the active instance.

### Where the strip's numbers come from

The strip shows n8n's own number where n8n has one, so Observe and n8n do not disagree. n8n is read for one instance with no workflow filter. The strip of a whole workspace and the strip of one workflow are span-derived.

| Number | From n8n when | Otherwise |
|---|---|---|
| Executions, failed, error rate, per hour, average run time | n8n Insights answers `GET /api/v1/insights/summary` for the window | Traces |
| p50 and p95 latency | The instance's `/metrics` has the `n8n_workflow_execution_duration_seconds` histogram with at least one run | Traces |
| Silent failures, LLM spend | Never. n8n does not report them | Traces |

- **Insights.** Not asked when the instance's capability record says the Insights API is absent (Community edition, an older n8n, or an API key without `insights:read`); refresh the record after a licence or key change. A 403, any other status, no answer, or a reply without `total` and `failed` falls back to traces. n8n needs a licence for a window under 24 hours. n8n's documentation says Insights counts production executions only, so its total can be lower than the number of traces; the tag's hover text gives both.
- **Duration histogram.** Needs `N8N_METRICS=true` on the main; the histogram is on by default there (`N8N_METRICS_INCLUDE_WORKFLOW_EXECUTION_DURATION`). It counts every run since the n8n process started, not the strip's 24 hours, and the card says "since n8n start". p50 and p95 are estimates between bucket bounds (16 buckets, 5 ms to 600 s), computed as Prometheus `histogram_quantile` does; a value above the last bound reads as 600 s. A custom `N8N_METRICS_PREFIX` is read from `queue.metrics_prefix` on the instance record, as for the queue gauges.
- **Traces.** An execution counts as failed when its root span reports `n8n.execution.status` `error` or `crashed`. A trace with no status on its root counts as failed when any span is `ERROR`. Latency is the span of each trace.
- n8n is asked at most once a minute per instance and window.
- `GET /api/otel/metrics` returns the numbers shown, `sources` (`n8n` or `traces` per number), `traces` (the span-derived set, always), and `n8n` (`insights` and `duration`, each with `available` and the `reason` it was not used). A rate or a latency with nothing to compute it from is `null`, not 0, and the card shows "n/a".

### Silent-failure detection

A trace is a silent failure when n8n reports the execution as `success` and a node resolves to `ERROR` or `LOW`. Detection runs when a batch carrying the `workflow.execute` root arrives, and again when a trace is opened.

| Detector | Signal |
|---|---|
| Silent error | Run-data fetched once per execution from the owning instance: a typed continued-error record (only with `AGD_HEALTH_TYPED_CONTINUATION=true`, and only a patched n8n writes it), then a node `executionStatus` of `error`, then an item-level `json.error` field. The last one is a content scan and can misfire on a legitimate `error` field. |
| Low output | Item counts on the span compared with the node's own history. A zero is `EMPTY` (informational) unless the node reliably produces output and had input, then it is `LOW`. Also catches large drops. |
| Dead-man's switch | A declared node with input available that produced no span, on a node that runs in nearly every execution. |

Each hit is written to the errors table with type `Silent failure`, so it shows on Overview, Insights and Executions / Errors.

Tunables, all `AGD_HEALTH_*` (defaults in brackets): `MIN_SAMPLES` (20, history needed before a node is judged), `WINDOW` (200, past runs read per node), `DROP_FACTOR` (0.1, output under this share of the node's median is low), `STEADY_ZERO_RATE` (0.05, highest zero-output rate for a steady producer), `SCAN_LOOSE_JSON_ERROR` (true, the `json.error` content scan), `TYPED_CONTINUATION` (false, read `taskData.continuation`; stock n8n through 2.48.6 never writes it), `DEADMAN_ENABLED` (true), `DEADMAN_MIN_RUN_RATE` (0.9, share of past runs a node must appear in).

### Backfill from execution history

**Rebuild traces** previews first (`GET /api/otel/backfill/preview`: completed, already traced, outside retention, rebuildable, plus a coverage warning when the instance discards successful run data), then runs (`POST /api/otel/backfill/run`, operator). One run at a time; a second answers 409. Progress arrives over the WebSocket. Executions older than the retention window are reported and not rebuilt. A real trace always replaces a rebuilt one.

`AGD_BACKFILL_MAX_EXECUTIONS` (500) caps one run; a request `limit` can lower it, never raise it. `AGD_BACKFILL_CONCURRENCY` (4) is the number of parallel execution fetches against the instance.

Trace ids. n8n stores the W3C `traceparent` of a run it traced on the execution (`tracingContext.traceparent`). A rebuilt trace takes its trace id and its root span id from there, so the id shown in Observe is the id the same run has in an external backend. Node span ids are derived. The root span also carries the value as `agd.backfill.traceparent`.

- No valid traceparent on the execution: the trace id is derived, as before.
- The trace id already holds spans in the store: the trace id is derived, and the traceparent stays on the root span. n8n puts a sub-workflow, and a webhook called with a `traceparent` header, in the caller's trace, and Observe keeps one execution per rebuilt trace.
- A run n8n did not trace has a traceparent only when the webhook caller sent one. The rebuilt trace then has the caller's trace id, and the caller's span id as its root span id.
- When n8n's own spans arrive under a trace id, rebuilt rows under that id are removed.
- A trace rebuilt before 2026-11-24 keeps its derived id until Rebuild traces runs over it again. The scheduled pull does not rebuild.

### Scheduled pull for instances that export no traces

n8n Cloud cannot export OTLP. The pull runs the backfill on an interval for named instances so their model usage reaches LLM Cost. It is off until `AGD_LLM_PULL_INSTANCES` is set, and read-only on n8n.

| Variable | Default | Meaning |
|---|---|---|
| `AGD_LLM_PULL_INSTANCES` | empty | Comma-separated instance names or ids. Names match case-insensitively. |
| `AGD_LLM_PULL_INTERVAL_SEC` | `300` | Seconds between passes. Floor 60. |
| `AGD_LLM_PULL_LOOKBACK_DAYS` | `7` | How far back a pass reads. |
| `AGD_LLM_PULL_MAX_EXECUTIONS` | `200` | Execution fetches per instance per pass. |

Only executions of workflows that hold a language-model node are fetched; the workflow set is cached for 15 minutes. An execution that already has a trace is skipped and does not count against the cap. If the workflow list cannot be read, the pass fetches nothing and reports `workflow list not readable`. Pulled history never opens silent-failure findings. The pull and the manual backfill share one lock.

`GET /api/otel/pull/status` (viewer) returns `enabled`, the three settings, and per instance the last pass: `scanned`, `backfilled`, `spans`, `errors`, `model_workflows`, `at`, `seconds`.

## Reliability

Four finding kinds per workflow, from daily run and failure counts in UTC. Today is never judged. Production runs only (modes `cli`, `error`, `evaluation`, `retry`, `trigger`, `webhook`).

| Kind | Fires when |
|---|---|
| Stopped running | Every day in the window is at or under 20 % of expected runs. The window is 1 day at 100 or more expected runs per day, 2 at 20 or more, 3 at 5 or more. |
| Failing more | The pooled 3-day failure rate is above the baseline median plus the larger of 4 MAD or 5 points, with at least 20 runs and 5 failures. |
| Running hot | The last full day is at 4 times expected or more, with at least 50 runs. |
| Keeps failing | Over 7 covered days with at least 20 runs: failure rate 10 % or more on 4 or more days, or 100 or more failures with 15 or more per day on 4 or more days. |

A baseline needs 14 covered days with runs inside a 35-day window. An instance with less is held: only Keeps failing is judged, and the view lists it under Held. Workflows under 5 runs per day produce no baseline findings.

The view has three tabs (Changed behaviour, Keeps failing, Dismissed), counts of open findings by severity, the last scan, and an Activity table per workflow (2, 4 or 8 weeks). **Dismiss** hides a finding for the current episode. **Snooze** applies to Keeps failing only: 1 to 30 days, with a reason of `expected`, `fix_planned` or `not_important`.

The scan runs at most once an hour on one replica, and on **Re-check now** (`POST /api/reliability/scan`, operator; 409 while one runs). An instance that cannot be read is skipped and listed under `unreachable` in the scan summary; its findings are kept as they are, never cleared by a walk that did not read it, and the rest of the fleet is scanned. The first scan of an instance backfills 35 days from its execution list. Thresholds are constants in `backend/modules/reliability/constants.py`; there are no env vars.

## Alerts

### Incidents

| Kind | Opened by |
|---|---|
| `failure` | A failed execution on a workflow with **Alert on every failure** switched on (workflow detail). Fed by the n8n event stream. |
| `finding` | A Reliability finding opening. Closes when the finding clears. |
| `cost`, `queue`, `system` | LLM Cost, Workers and other modules. |

Failure incident timing: the first message goes out 30 seconds after the first failure and carries the count reached. A reminder follows every 4 hours while failures continue. The incident recovers on a success followed by 30 minutes without a failure, and closes without a message after 7 days of silence. **Acknowledge** stops the opened message and reminders. **Snooze** (failure incidents only) takes 24 hours or 7 days through the API; the workflow detail offers 24 hours.

### Owners and routing

Owners are set by hand on the workflow detail, each as `primary` or `backup` with a name and an optional Slack user id. Routing order:

1. The primary owner with a Slack user id, else the earliest backup with one, gets a direct message.
2. Every subscription whose scope (fleet, workspace, instance or workflow), kinds and minimum severity match.
3. The catch-all, only when no owner can be reached. With the catch-all off, alerts for unowned workflows reach nobody.

A recipient reached by several routes gets one message.

### Destinations

Settings, Alerts (admin). Types: Slack, Discord, signed webhook.

- **Slack**: a channel or user id uses the bot token in `SLACK_BOT_TOKEN`. An incoming webhook URL needs no token.
- **Signed webhook**: Standard Webhooks headers (`webhook-id`, `webhook-timestamp`, `webhook-signature`). The secret is shown once on create. After **Rotate secret** the previous secret stays valid for 7 days. The receiver URL passes the egress guard.

**Send test** delivers a test message. Three dead deliveries in a row mark a destination `failing`. Delivery retries after 1 minute, 5 minutes, 30 minutes, 2 hours and 12 hours; the sixth failure is dead. The **Alert log** lists every delivery by state (Not sent, Retrying, Sent, All). Outbox rows are kept 30 days. `AGD_PUBLIC_URL` (or `AGD_BASE_URL`) is the base for links in messages.

## Not built

- Scheduled gap-fill of traces for exporting instances (spec `2026-08-14`, phase 2). The scheduled pull above is the only timed backfill; it has no response size cap, no per-instance switch in the UI, and its last-pass status is held in memory and lost on restart.
- Reliability: a "slower than usual" kind, non-daily cadences, a per-workflow hold (the hold is per instance).
- Alerts: email channel, digests, per-user preferences, ownership suggestions, escalation and on-call, an admin alert when a destination goes `failing`.
- A screen for subscriptions other than the catch-all. They exist in the API only (`/api/alerts/subscriptions`).
