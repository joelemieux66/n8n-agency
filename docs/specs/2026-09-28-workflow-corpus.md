# Workflow corpus

Status: DRAFT (2026-09-28). Design port of Manifest's sync engine (`apps/server/docs/sync.md`, `services/node-extractor.service.ts`, `shared/utils/candidacy.ts` at `0fba01a`). Portfolio: `2026-09-28-manifest-port-candidates.md`.

## What it is

AGD holds no copy of workflow definitions; every list and detail is a live proxy call to n8n. Every Manifest analysis worth porting (dependencies, clutter, duplicates, services, owner inference, drift) runs over a synced corpus. This module, `backend/modules/n8n_corpus/`, keeps a per-instance snapshot of workflow definitions in Postgres, refreshed on a schedule and on demand, and exposes what the analyses need. It is read-only against n8n.

## Rules carried over

- **The estate is never resident at once.** Pages of 250 are parsed, extracted and upserted before the next page is fetched. Whole-corpus work (stale sweep, dependency edges) runs once after the last page and reads the database, never a buffered payload list. Manifest's earlier design held about 1 GB of heap for a 13.5k-workflow estate and was OOM-killed on 9 of 13 nights.
- **A partial walk marks nothing deleted** and rebuilds no edges; its run row says so. The stale sweep needs a complete walk.
- **A dependency edge is written only when the configuration would work at runtime.** A path or id match is necessary, not sufficient. Each detection kind ships tests for positive, near-miss negative, shape variation and malformed input.
- **Disabled nodes are dropped** from every capability fact (triggers, calls, services).
- **Content hash** over the normalized node array, so a re-sync with no change costs nothing downstream and drift detection has a baseline.

## Data model (migration 013)

- `workflow_snapshots(instance_id, workflow_id, name, active, archived, created_at, updated_at, version_id, project_id, tags_json, nodes_summary_json, trigger_types_json, content_hash, raw_json, synced_at, deleted_at)` PK `(instance_id, workflow_id)`. `nodes_summary_json` is `[{type, name, disabled}]`; `raw_json` is the payload as fetched. Raw JSON embeds credential ids and hostnames: it stays in Postgres and every export or API read goes through the existing `audit.scrub`.
- `workflow_dependencies(instance_id, from_workflow_id, to_workflow_id, kind execute_workflow|tool_workflow|http_webhook|queue, is_auto, evidence_json)` PK `(instance_id, from_workflow_id, to_workflow_id, kind)`. Manual edges have `is_auto = false` and survive the sweep.
- `corpus_sync_runs(id, instance_id, started_at, finished_at, last_heartbeat_at, status pending|running|succeeded|failed|cancelled|abandoned, pages, imported, updated, deleted, error_message)`.

## Sync

Leader job (`llm_cost.hub` pattern) per instance, default every 60 minutes with an optional active window, plus `POST /sync`. Steps in order: `/workflows` paged with per-page upsert; whole-corpus pass (stale sweep, dependency edges); mark the run. A run is `abandoned` after 30 s without a heartbeat, reaped on read and at the next start. Existing `export_all_workflows` stays for backups; this is the analysis store.

## Dependency detection

| Kind | Source node | Match |
|---|---|---|
| `execute_workflow` | Execute Workflow, `parameters.workflowId` as a string or `{value}` | target id exists on the same instance |
| `tool_workflow` | LangChain tool workflow node, same parameter shape | same |
| `http_webhook` | HTTP Request `parameters.url` matching `/webhook(-test)?/<path>` | a Webhook trigger on the same instance with that path and a compatible method (`httpMethod`, default GET) |
| `queue` | Redis, RabbitMQ, Kafka and the other queue nodes | a producer and a consumer on the same channel or queue name |

Dynamic values (expressions) produce no edge.

## Consumers

1. **Promotion preflight (first, Small).** `n8n_promote.preflight` gains a dependency check next to the credential check: a promoted workflow that calls a sub-workflow or posts to a webhook path absent on the target is a warning by default and a block when the operator asks for strict mode. Matching on the target is by id, then by name.
2. **Reliability evidence.** Callers of a failing workflow, `estate_share` per instance.
3. **Workflows view.** Health sparkline and chips without a round trip to n8n; "View dependencies" on the detail.
4. **Clutter candidates (later).** Manifest's gate, recorded here so the port does not re-derive it: a workflow is a candidate iff it is not suppressed, at least one passive family fires (dormancy: inactive or no triggers; staleness: created long ago and not updated recently) and at least one sharp family fires (structural: orphaned or nothing live; orphaned sub-workflow with no live caller; naming: exact or anchored throwaway names only, never substring; describability, which sharpens but never originates). Suppressors: has an owner, a recent execution, a native description, meaningful sticky notes. A dismissal is keyed on the family set and re-surfaces only when a new family appears. AGD never deletes; a "mark for removal" follows the source and resolves when n8n stops holding the workflow.
5. **Config drift detection** (roadmap, Future) gets its baseline from `content_hash`.

## API

`/api/corpus`, reads viewer, sync operator, workspace scope on reads.

| Route | |
|---|---|
| `GET /instances/{instance_id}/status` | last run, counts, staleness |
| `POST /instances/{instance_id}/sync` | sync now, 409 while running |
| `GET /workflows/{instance_id}/{workflow_id}` | the snapshot without `raw_json` |
| `GET /workflows/{instance_id}/{workflow_id}/dependencies` | in and out edges with evidence |
| `POST /workflows/{instance_id}/{workflow_id}/dependencies` | a manual edge |

## Not built / open

- Services and credential inventory, duplicate detection: need this corpus; separate specs when scheduled.
- Owner inference reads project membership and version authors; it belongs to alert routing phase 2 and reads `project_id` and `version_id` from here.
