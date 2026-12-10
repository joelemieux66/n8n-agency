# Manifest port candidates

Status: DRAFT (2026-09-28). Read against `n8n-io/manifest` at `0fba01a` (2026-09-28) and agdenterprise `main`. Follows the gap analysis in the FDE harness casework `agd-agency-product` (2026-09-25), which ranked AGD behind Manifest on alerts and both products missing client isolation and ROI.

## Ground rules

- **Design port, not code port.** Manifest is TypeScript, Hono, Drizzle, SQLite. AGD is Python, FastAPI, Postgres, vanilla JS. What moves is rules, thresholds, data shapes and honesty rules. No Manifest source is copied: both repos carry the Sustainable Use License under different owners, and the provenance statement in the gap analysis must stay clean.
- **Value axis** is the four agency needs from the 2026-09-25 research: (1) multi-instance access, (2) observability, (3) ROI, (4) proactive alerts.
- **Cost axis** is AGD effort: Small under 2 days, Medium under a week, Large multi-week. A feature is one module under `backend/modules/`, one migration, one view.
- **Do not regress what AGD has and Manifest lacks:** execution polling for Community instances, traces, write actions. Every ported analysis must run on poll-fed data as well as pushed events.

## Candidates

| # | Feature | Need | Manifest size (non-test TS) | AGD prerequisite | Cost | Verdict |
|---|---|---|---|---|---|---|
| 1 | Reliability findings: stopped running, failing more, running hot, keeps failing, with a source-level gate and a coverage ledger | 2, 4 | 1.7k anomaly + shared detectors | `n8n_events` already stores success and failed events; needs daily rollups | Medium | **Spec:** `2026-09-28-reliability-findings.md` |
| 2 | Alert routing: owners, watchers, catch-all, incident lifecycle, outbox, retrying delivery, signed webhooks, ack and snooze, alert log. Digests in phase 2 | 4 | 5.8k alerting + 1.3k notifications | `notifications` (270 lines) becomes the sink layer; needs a workflow owner table | Medium phase 1, Large complete | **Spec:** `2026-09-28-alert-routing.md` |
| 3 | Consumption meter: successful executions against a plan allowance, per instance and pooled per workspace (client) | 3, 1 | 0.7k | `insights` aggregator already walks executions; licensed path through the capability record | Small | **Spec:** `2026-09-28-consumption-meter.md` |
| 4 | Workflow corpus: synced workflow snapshots per instance in Postgres | enabler for 5 to 8 | 1.0k sync | none; `export_all_workflows` exists | Small to Medium | **Spec:** `2026-09-28-workflow-corpus.md` |
| 5 | Dependency detection (Execute Workflow, agent tool workflow, HTTP to webhook, queues) feeding the promotion preflight | 1 | 0.35k extractor + matching | 4 | Small after 4 | In the corpus spec, first consumer |
| 6 | Clutter candidates (passive plus sharp family gate, suppressors, never deletes) | hygiene | 1.9k + shared scoring | 4, owners from 2 | Medium | Later; rules recorded in the corpus spec |
| 7 | Service and credential inventory with create, read, update, delete per entity | governance | 1.7k + 1.5k generated catalog | 4 | Medium to Large | Defer; catalog is generated from api.n8n.io and needs its own pipeline |
| 8 | Duplicate detection | hygiene | 1.6k | 4 | Medium | Defer |
| 9 | Ownership inference (active version author, sole project member or admin, handoff) | 4 | 2.7k | licensed instances only, over the owner session | Medium | Phase 2 of alert routing |
| 10 | Business taxonomy, map, AI organize and descriptions | governance | 2.5k AI + graph | 4 | Large | Not for AGD. Manifest's ground, per the gap analysis recommendation |
| 11 | Read-only mode (write modules off) | trust | n/a | n/a | Small | Not a port; separate spec, gates the agency beta with client isolation |

## Sequencing

1. **Sprint A.** Consumption meter (small and visible to Miha's business case), ingest hardening (buffer and flush, in the reliability spec), reliability findings with the four detectors and the view.
2. **Sprint B.** Alert routing phase 1: owners, catch-all, outbox, delivery, Slack, Discord and signed webhook destinations, ack and snooze, log. Reliability findings and failure incidents become the first alert kinds; `llm_cost` alerts migrate onto it.
3. **Sprint C.** Workflow corpus, then dependency detection wired into `n8n_promote.preflight`.
4. **Afterwards.** Digests, ownership inference, clutter candidates.

Items 1 to 3 close the "AGD is behind on alerts" line in the gap analysis scorecard and give the agency beta a per-client usage figure. Item 4 is what makes every later analysis cheap.

## Not ported, and why

- Email delivery and per-user notification preferences: AGD has no mailer. Slack, Discord and webhook first; `email` is a reserved channel in the outbox.
- Sample estate and demo seeding: Manifest demo tooling.
- SQLite-specific plans, `BEGIN IMMEDIATE`, unref'd heartbeat timers: AGD already has the Postgres advisory-lock leader pattern from `llm_cost.hub`.
- Business taxonomy and map: the governance layer stays Manifest's.
