# Alert routing

Status: IMPLEMENTED phase 1 (2026-09-28, `backend/modules/alerts/`, migration 013; digests, email channel and ownership inference deferred). Was DRAFT (2026-09-28). Design port of Manifest's G1 alerting (`apps/server/docs/alerting.md`, `services/alerting/*`, `webhook-signature.ts` at `0fba01a`) onto AGD's `notifications` module. Portfolio: `2026-09-28-manifest-port-candidates.md`. This is the item the gap analysis marked "AGD is behind here".

## What it is

Today `notifications` maps an event class to a Slack and a Discord channel with an in-memory coalesce window. This spec replaces that with alerts that have a lifecycle, recipients resolved by rule, an outbox with idempotency, retrying delivery with a per-row record, and signed webhook destinations. Slack and Discord stay as sinks; a generic signed webhook joins them; email is reserved for when AGD has a mailer.

Two phases. Phase 1 is everything below except digests and ownership inference.

## Alert kinds

| Kind | Source | Phase |
|---|---|---|
| `failure` | per-workflow failure incidents from the event flush, opt-in per workflow | 1 |
| `finding` | `reliability` findings opening and clearing | 1 |
| `coverage` | an instance's stream silent or rejected, or its poll failing | 1 |
| `cost` | `llm_cost.alerts` transitions, migrated off `dispatch.send` | 1 |
| `health` | role readiness from `health` (Docker and Kubernetes) | 2 |
| `promotion` | a rollback in `n8n_promote` | 2 |
| `system` | compatibility: anything still calling `dispatch.send(event_class)` | 1 |

## Failure incidents

Numbers are Manifest's. The flush opens and the tick announces; the rules are a pure table both apply without re-deciding.

| Transition | When | Written by |
|---|---|---|
| open | failures on a key with no open incident. Sends nothing | flush |
| `opened` | 30 s after the first failure, open and not snoozed, rendered with the count reached | tick |
| `reminder` | a flush absorbs a failure and the last message was 4 h ago or more | flush |
| `recovered` | a counted success strictly after the last failure, 30 min quiet since it | tick |
| closed silently | 7 days without a failure; opt-in turned off; a recovery of an incident whose `opened` never went out; unreadable evidence | tick |

Opt-in per workflow needs an event source (push or poll); turning it off closes open incidents in the same transaction. "Failing again" is the opening title when a closed incident exists on the key. Acknowledge and Snooze (24 h or 7 days) stop `opened` and `reminder`, never a closure. Evidence: latest failure's node, class, scrubbed message and execution id, `last_success_at`, and callers once the corpus exists.

## Who hears about it

`recipients_for` is pure and table-tested. Four routes, and **only `owner` obligates**:

| Route | Who | Rank |
|---|---|---|
| `owner` | the one confirmed primary owner, else the earliest confirmed backup, else nobody. Never both | 1 |
| `source_admin` | coverage alerts only: the instance's operators | 2 |
| `subscription` | a watch whose scope (workflow, instance, workspace, fleet) contains the alert, with `min_severity`, kinds, `recoveries`, frequency `immediate | hourly | daily` | 3 |
| `catch_all` | admins and destinations on the catch-all, exactly when no owner resolves | 4 |

One recipient reached several ways gets one row at its most immediate frequency. The catch-all is on when any row exists; when the last admin or destination leaves by demotion, deactivation or a `410`, every active admin is put back on it in the same transaction, so the backstop never goes dark by attrition. Below `high`, a catch-all admin gets findings in the scan digest (phase 2), not immediately; webhook destinations stay immediate.

### Owners

Phase 1 owners are set by hand from the workflow detail: `workflow_owners(instance_id, workflow_id, role primary|backup, name, email, slack_user_id, agd_user, confirmed_by, confirmed_at)`. Free text is allowed; a row with no reachable channel is passed over like a missing one.

Phase 2 adds suggestions, never assignments: `sole_project_member`, `sole_project_admin` from licensed project membership over the owner session, `active_version_author` where the versions endpoint answers, each with an evidence key so a rejected suggestion is only re-raised on new evidence. Acting on an alert can confirm ownership ("Claim") when the reader is the suggested or derived owner.

## Outbox

`alert_notifications`, one row per transition and recipient, written in the caller's transaction and rendered at enqueue so the log shows what went out. `idempotency_key = alert_id|transition|recipient_key|bucket`, bucket = 15-minute floor, under a UNIQUE index with `ON CONFLICT DO NOTHING`: nobody is told twice about one transition in a quarter hour however often a loop raises it. A digest frequency writes no row. A disabled destination writes no row. Settled rows (`sent`, `dead`) are swept after 30 days.

## Delivery

A leader job (`pg_try_advisory_lock`, the `llm_cost.hub` pattern) takes due rows (`pending | failed`, `not_before <= now`), 50 per run. The attempt is counted before the send in one compare-and-swap, so a process dying mid-send leaves a row that comes due again and a poison message still reaches `dead`. Backoff 1 min, 5 min, 30 min, 2 h, 12 h; the sixth failure is `dead`. `last_error` clipped to 500 chars. Triggers: after an enqueue (deferred past the transaction), on the tick, and again after a run that moved rows and left rows due.

Dead without an attempt, each a code the log turns into a sentence: `recipient_gone`, `recipient_inactive`, `destination_disabled`, `destination_unreadable`, `unreadable_payload`, `no_mailer`, `interrupted`. `receiver_gone` is the one code with an attempt: a `410` kills the row, switches the destination off, and refills the catch-all if it was the last recipient.

## Destinations

`alert_destinations(id, type slack|discord|webhook, name, enabled, config_encrypted, last_delivery_state, created_at, updated_at)`. Slack and Discord reuse the existing sinks with their channel in config. For `webhook`:

- The URL is a secret: encrypted with the existing `decrypt_value` key, never read back, the host is shown.
- Egress is checked through `backend/net.py` before save and on every attempt; a refusal names the host, never the path. Redirects are never followed; `2xx` is sent.
- Standard Webhooks headers: `webhook-id` (the outbox row id, stable across retries), `webhook-timestamp` (seconds, taken at the attempt), `webhook-signature` `v1,<base64 HMAC-SHA256 over "id.timestamp.body">`, one per active secret. Rotation keeps the previous secret signing for 7 days.
- Body: `{id, type, occurredAt, title, alert: {id, kind, severity, state, transition, dedupKey, workflow, instance, evidence}, links: {workflow, instance, execution, acknowledge}}`. Every key present, `null` when unknown, times ISO 8601 UTC.
- Send test goes through the delivery path and writes nothing; a receiver's 4xx is `sent: false`, not an HTTP error.
- **n8n routing template**: a downloadable workflow (Webhook, Code verifying the HMAC in plain JavaScript since stock n8n allows no `require('crypto')`, If, Respond to Webhook 204 or 401) that relays to Slack, Teams or PagerDuty. Each download listens on its own path. Ships from `backend/skills_seed`-style static JSON with the path and secret placeholder substituted.

## Alert log

`GET /api/alerts/log?filter=not_sent|retrying|sent|all&page=`, admin only since it names recipients. A page of 50 **alerts**, not deliveries: grouped by alert, each with its recipients, routes, channels and per-delivery state, "Sent to 13 of 14 recipients", the route as it was at the time. Buckets partition: not sent (any dead), retrying (none dead, some pending or failed), sent (all sent). A group is `flapping` when it reopened within 6 h of the previous close on the same subject (instance for coverage, workflow for failure and finding). Digests list beside the page.

## Digests (phase 2)

A watch at hourly or daily gets one message per slot listing what changed in `(last claimed slot, slot]`: `opened`, `still_failing`, `opened_and_closed`, `closed` with its `close_reason`. An empty window claims the slot and sends nothing. The first sight of a recipient is a baseline. Missed slots collapse into one digest, at most 48 h back. Daily is at the recipient's `daily_at` in their zone, UTC when none is saved. The scan digest is the catch-all's medium and low findings, once per scan, with a weekly floor listing what is still open. Slack and Discord destinations can take digests; webhooks stay immediate.

## Data model (migration 013)

`alerts(id, kind, severity, state open|acknowledged|closed, instance_id, workflow_id, dedup_key, finding_id, opened_at, last_seen_at, last_notified_at, acknowledged_by, acknowledged_at, snoozed_until, closed_at, close_reason, evidence_json)` with a partial unique index on open `(dedup_key)`; `alert_subscriptions(id, agd_user, destination_id, scope_type, scope_id, kinds, min_severity, recoveries, frequency)`; `alert_destinations`; `alert_notifications(id, alert_id, transition, route, subscription_id, recipient_kind, recipient_key, channel, payload_json, state, attempts, not_before, last_error, idempotency_key, created_at)`; `alert_automation_settings(instance_id, workflow_id, failure_alerts)`; `workflow_owners`; `alert_digest_slots` (phase 2).

`close_reason` values: `normal`, `rule_changed` (tells nobody), `archived`, `deleted`, `aged_out`, `disabled`, `superseded`, `auto_closed`, `unreadable`. A finding's cleared message says "no longer reported", never "back to normal": the detector cannot tell recovery from too little data.

## API

`/api/alerts`. Reads viewer; acknowledge, snooze and workflow settings operator; catch-all, destinations and log admin.

| Route | |
|---|---|
| `GET/PUT /workflows/{instance_id}/{workflow_id}/settings` | failure opt-in; ON is 409 when no event source, OFF closes open incidents |
| `GET /workflows/{instance_id}/{workflow_id}/open` | open and acknowledged alerts for the Activity banner, plus `claimable` |
| `POST /{id}/acknowledge`, `POST /{id}/snooze {durationMs}` | idempotent; snooze is 409 on a finding |
| `GET/POST /subscriptions`, `PUT/DELETE /subscriptions/{id}` | watches |
| `GET/PUT /catch-all` | admins and destinations, compare-and-swap on the admin list |
| `GET/POST /destinations`, `PUT/DELETE /destinations/{id}`, `POST /destinations/{id}/rotate`, `POST /destinations/{id}/test`, `GET /destinations/n8n-template` | delivery targets |
| `GET /log` | the alert log |
| `GET/PUT/DELETE /workflows/{instance_id}/{workflow_id}/owners` | owners |

Compatibility: `notifications.dispatch.send(event_class, text)` stays as a facade that opens a `system` alert routed to the catch-all, so `llm_cost`, backups and the agents keep working while they migrate to typed kinds.

## UI

Settings › Alerts: Delivery (destinations with test send and rotate, catch-all card with the invite hint), Watches, Log. Workflow detail: Owners, failure-alert toggle, an Activity banner with Acknowledge, Snooze and Claim. Errors view rows link to their incident.

## Not built / open

- Email channel and per-user notification preferences: no mailer in AGD yet.
- An admin alert when a destination goes `failing` (Manifest has the same gap).
- Escalation, on-call, mobile push: out of G1 in both products.
