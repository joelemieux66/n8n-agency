# Consumption meter

Status: IMPLEMENTED phase 1 (2026-09-28, `backend/modules/insights/consumption.py`, migration 012). Was DRAFT (2026-09-28). Design port of Manifest's `consumption.service.ts` and shared `computeConsumption` at `0fba01a`. Portfolio: `2026-09-28-manifest-port-candidates.md`.

## What it is

Successful executions pooled per scope (instance, workspace, fleet) and measured against a configured allowance (the plan's executions per contract period): used, pace against time elapsed, projected run-out date, cumulative against ideal. For an agency the workspace is the client, so this is per-client plan headroom before an overage conversation. It is the contract-usage half of the ROI need; the value half (time saved) stays open.

Lives inside `backend/modules/insights/` as a second aggregator plus a panel in the Insights view. No new nav item.

## Honesty contract

- **Successful = total minus failed**, from n8n's own numbers. An estimate of plan usage, labelled so; never presented as the invoice.
- **The meter is one direct summary query per instance per refresh**, stored as a snapshot. It is never reconstructed from trend buckets.
- **The trend is separate**: n8n's public API has no by-time endpoint, so buckets are delta queries per refresh interval; the first refresh backfills at most 12 buckets of 30 days back to the anchor.
- **A failed refresh keeps the last good snapshot**, flagged `stale`, until the next success. Zeroing it would understate the meter, the dangerous direction. Same rule as `llm_cost`.
- **A value that could not be read is `null`**, rendered `--`.
- **Baseline for old contracts.** When the contract started before the instance's insights retention, the operator sets `baseline_successful` as of a date, and the anchor moves to that date.

## Sources

| Path | When | Reads |
|---|---|---|
| licensed | `capabilities` on the instance record says the insights endpoints answer | `GET /insights/summary?startDate=<anchor>&endDate=now` |
| community | otherwise | the existing `insights.aggregator` executions walk, counting `status` per execution under the same page caps; reports `history_capped` when the cap truncates the window |

Per-instance reporting status: `reporting | history_capped | key_missing_scope | stale | error`.

## Data model (migration 012, shared with reliability)

- `consumption_allowances(id, scope_type instance|workspace|fleet, scope_id, allowance_executions, period_start, period_end, baseline_successful, baseline_as_of, updated_by, updated_at)`. One active allowance per scope.
- `consumption_snapshots(instance_id, reporting_status, successful, total, failed, window_start, window_end, message, synced_at)` PK `instance_id`.
- `consumption_buckets(instance_id, bucket_start, bucket_end, successful, total, failed)` PK `(instance_id, bucket_start)`.

## Scheduler

Leader job every 15 minutes (`llm_cost.hub` pattern), plus `POST /refresh`. With no allowance configured the meter still runs over a default 90-day window so the panel shows raw consumption before setup.

## API

`/api/insights/consumption`, reads viewer, allowance writes operator, workspace scope on reads.

| Route | |
|---|---|
| `GET /summary?scope_type&scope_id` | used, allowance, percent, elapsed percent, pace, projected run-out, per-instance status rows |
| `GET /trend?scope_type&scope_id` | cumulative series and the ideal line |
| `GET /allowances`, `PUT /allowances/{scope_type}/{scope_id}`, `DELETE ...` | contract configuration |
| `POST /refresh` | refresh now |

## UI

Insights view: a Consumption panel with the meter, pace sentence, run-out date and the cumulative chart; a per-instance table with status. Overview gets a compact tile. When a workspace is active the panel scopes to it.

## Not built / open

- Reconciliation against n8n Cloud invoices.
- Per-client ROI report: pair this meter with `llm_cost` attributed spend per workspace and a scheduled PDF or webhook export. Tracked in the casework, not here.
