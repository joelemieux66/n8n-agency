# Reliability findings

Status: IMPLEMENTED phase 1 (2026-09-28, `backend/modules/reliability/`, migration 012; ingest buffering and digests deferred). Was DRAFT (2026-09-28). Design port of Manifest's anomaly detectors (`apps/server/docs/anomalies.md`, `event-ingest.md`, `packages/shared/src/constants/anomaly.ts` at `0fba01a`) onto AGD's `n8n_events`. Portfolio: `2026-09-28-manifest-port-candidates.md`.

## What it is

A core module `backend/modules/reliability/` that turns the event stream into a per-workflow daily history and judges each workflow against its own recent past. A **finding** is a read-only, evidence-carrying, dismissable record. Four kinds, one scan, one table. The view is **Reliability** with three tabs: Changed behaviour, Keeps failing, Dismissed. Nothing here writes to n8n.

AGD keeps its real-time error feed (`errors`) and traces (`observability`); this adds the statistical layer Manifest has and AGD lacks (gap analysis need 2).

## Honesty contract

- **Coverage before zero.** A missing rollup row is zero only on a day AGD was listening to that instance (a `reliability_daily_coverage` row). Every other day is `unknown`. `volume_drop` treats an uncovered day in its window as fatal; `failure_rate_shift` drops it and re-checks its floors on what remains.
- **Today is excluded** from every window. A partial day looks like a drop.
- **Source-level gate first.** The instance's own summed series is judged for collapse before any workflow under it. A collapse suppresses every `volume_drop` on that instance and raises one `coverage_warning`.
- **A deactivated workflow is never a `volume_drop`.**
- **Held, not cleared.** An instance with fewer than 14 covered days has its baseline findings held; below 7 covered days it is skipped entirely. "Nothing fired" on thin data is not "recovered".
- **Clearing is a set difference over a complete scan.** Every stored finding starts stale; the walk removes the ones it reached; the rest are deleted. One instance failing fails the whole scan, so a skipped instance can never have its findings swept.
- **Every threshold lives in `constants.py`** with its reason, and the evidence card repeats it back ("against 2.1 % typical").
- **Push and poll feed one rollup.** A Community instance's poll writes the same rows and its own coverage row per polled day.

## Inputs

Events `n8n.workflow.success` and `n8n.workflow.failed` from `n8n_events.payload_json`. `payload.mode` picks the bucket; `n8n.workflow.cancelled` marks its execution so a paired `failed` is not counted; `started` and `node.*` are ignored.

| Bucket | Modes | Counted in |
|---|---|---|
| `production` | `cli` `error` `evaluation` `retry` `trigger` `webhook` | runs, successes, failures, the coverage ledger |
| `subworkflow` | `integrated` | `sub_runs`, `sub_successes`, `sub_failures` |
| `excluded` | `agent` `chat` `internal` `manual`, absent, unknown | nothing (still counts as `events_received`) |

Failure rate pools both buckets. Volume kinds and estate totals are production only. The poll path reads `mode` and `status` from `/executions` directly.

### Ingest hardening (prerequisite)

`POST /api/n8n/events/ingest/{instance_id}` today inserts into Postgres and fans out on the request path. n8n's log-streaming destination has a circuit breaker that opens on slow deliveries and then drops events without retry. Change: authenticate against an in-memory token cache, fold the event into a buffer, return 202. A flusher (10 s, or early at 5,000 keys) writes `n8n_events`, the rollup deltas, the coverage row and the error rows in one transaction, and runs the existing fan-out after commit. Redelivery dedup stays on `(instance_id, event_id)`. A `ts` more than 5 min ahead of receipt is filed under receipt time.

## Detectors

Numbers are Manifest's (`DETECTOR_VERSION` 3), kept so the two products agree on what a finding is.

| Kind | Label | Rule | Window |
|---|---|---|---|
| `volume_drop` | Stopped running | every day at or under 20 % of the same-weekday expectation; ladder by expected volume: 100+/day fires after 1 quiet day, 20+ after 2, 5+ after 3 | 1 to 3 days |
| `failure_rate_shift` | Failing more | pooled 3-day failure rate clears the baseline bar (median plus MAD over the covered baseline) | 3 days pooled |
| `volume_spike` | Running hot | last full day at or above 4x expectation and at or above 50 runs; `high` at 10x | 1 day |
| `chronic_failures` | Keeps failing | 7 full covered days with at least 20 runs; rate rule: window rate at or above 10 % on at least 4 days; volume rule: at least 100 failures with at least 4 days at 15 or more; `high` at 25 % or 500 failures; `since_day` walks back through 28 days and stops at an uncovered day | 7 days |

Eligibility for the three baseline kinds: 35-day window, 14 covered baseline days, 5 runs per day floor. A workflow can carry all four at once; no kind suppresses another. `score = severity_weight * log10(1 + magnitude)`; the queue sorts by severity, then score; the score is never rendered.

Evidence per finding: the series it judged, the expectation, the bar, `estate_share` (this workflow's failures over all failures on covered instances in the window, computed once per scan), top 5 normalized error keys from `errors`, and callers from the corpus once `2026-09-28-workflow-corpus.md` lands.

## Data model (migration 012)

- `reliability_daily_rollup(instance_id, workflow_id, utc_day, runs, successes, failures, sub_runs, sub_successes, sub_failures)` PK `(instance_id, workflow_id, utc_day)`. Sparse: a row exists only for a day with a counted run.
- `reliability_daily_coverage(instance_id, utc_day, events_received, counted_runs)` PK `(instance_id, utc_day)`. The ledger.
- `reliability_findings(id, instance_id, workflow_id, kind, severity, score, magnitude, first_seen_at, last_seen_at, detector_version, evidence_json)` UNIQUE `(instance_id, workflow_id, kind)`. The episode is the unit.
- `reliability_dismissals(instance_id, workflow_id, kind, reason, expires_at, dismissed_severity, dismissed_by, created_at)`. Episode dismissals have `expires_at` null and go with the clear. `chronic_failures` dismissals are snoozes: `reason` in `expected | fix_planned | not_important` and `days` in 1..30, `expires_at` = 00:00 UTC of today plus days; a snooze survives a clear and ends on expiry or when the finding comes back at a higher severity.
- `reliability_scans(id, started_at, finished_at, status, summary_json)`. One active scan is the lock.

Retention: 400 days on rollups and coverage, swept as the scan's last step, one bounded batch per scan.

## Scan

Leader-elected like `llm_cost.hub` (`pg_try_advisory_lock`). Triggers: after a flush, at most hourly measured from the last terminal run; `POST /api/reliability/scan` (operator, 409 with the running scan id); after a backfill that published. Every instance is walked, streaming or not. Paged, yielding between pages.

Backfill: when reliability is enabled on an instance, walk `/executions` back 35 days into rollups and coverage. Community instances get this from the existing poll.

## API

`/api/reliability`, reads viewer, writes operator, workspace scope on reads through `backend/workspaces.py`.

| Route | |
|---|---|
| `GET /findings?kind&severity&instance_id&workflow_id&tab=changed\|chronic\|dismissed` | the queue, sorted severity then score |
| `GET /findings/{id}` | one finding with parsed evidence (`evidence: null` when unreadable, still listed) |
| `POST /findings/{id}/dismiss` `{reason, days?}` | 404 when not currently a finding; 400 when a chronic dismissal lacks reason or days |
| `DELETE /findings/{id}/dismiss` | undo, needs no finding |
| `GET /summary` | header tiles: open by severity, coverage warnings, today against the 28-day median |
| `GET /workflows/{instance_id}/{workflow_id}/activity?weeks=2\|4\|8` | the day table and sparkline |
| `POST /scan` | Re-check now |

## UI

`frontend/js/views/reliability.js`, nav entry from `manifest.json`. Overview card "Open findings by severity". Workflows list rows gain a 14-day sparkline and the chips "Changed behaviour" and "Keeps failing". Workflow detail gains an Activity tab (runs and failures per day, both buckets labelled).

## Alerting hook

A finding opening or clearing is an alert transition for `2026-09-28-alert-routing.md`. Until that ships, a `high` finding opening calls `notifications.dispatch.send("reliability.finding", ...)` (route seeded with empty channels).

## Not built / open

- Detector-level explicit `unknown` (Manifest's own open item); the hold is per instance, not per workflow.
- Duration metrics: AGD has traces in `observability`; a "slower than usual" kind joins later on `otel_spans`.
- Non-daily cadences: v1 judges daily-cadence workflows only, by design.
