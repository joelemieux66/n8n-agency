# n8n log streaming ingest (WS-3)

Date: 2026-09-20. Status: built. Plan of record: Agenius `knowledge/docs/plan-2026-09-19-n8n-enterprise-fold-in.md`, workstream 3.

## Rule

AGD is a control plane over either n8n edition. A Community instance keeps the execution poll and the global error handler; a licensed instance may push its native log stream into AGD. The operator picks per instance. Nothing in the poll path changed.

## Ground truth (n8n 2.37.10, lab1)

- 121 event types in seven groups: `n8n.audit` (92), `n8n.ai` (14), `n8n.queue` (5), `n8n.workflow` (4), `n8n.node`, `n8n.worker`, `n8n.runner` (2 each). Subscriptions are prefixes.
- Destination create body: `type: webhook`, `label`, `enabled`, `url`, `method`, `sendHeaders: true`, `specifyHeaders: keypair`, `headerParameters.parameters[{name, value}]`, `anonymizeAuditMessages`, `subscribedEvents`. A body with only `type` fails the oneOf validation.
- Delivery is one JSON object per POST: `{id, eventName, message, ts, payload}`, `User-Agent: n8n`. `n8n.workflow.*` carries `executionId, workflowId, workflowName, projectId, projectName, mode, isManual, success`; failed adds `lastNodeExecuted, errorMessage`; audit login carries `userId, _email, globalRole`.
- A failing destination is circuit-broken by n8n, so the receiver answers `202` before doing anything slow.
- Enterprise API keys freeze their scope list at mint; a key minted before licensing gets `403` on `/settings/log-streaming/*`.

## Design

IN: `PUT /api/n8n/events/instances/{id}/source` with `push` + callback URL + groups.
DO: probe `event-types` (403 = refuse with the scope-freeze explanation), mint a bearer, store it as `$N8N_EVENTS_<name>` in the secrets store, create the destination pointing at `<callback>/api/n8n/events/ingest/{id}`, persist `event_source`, `events_token`, `events_destination_id`, `events_callback_url`, `events_groups` on the instance record (`data/config.json`).
ON FAILURE: `409` when n8n has no log streaming, `502` when the destination call fails; the instance stays on poll.

IN: `POST /api/n8n/events/ingest/{id}` from n8n.
DO: bearer compare (constant-time) against the instance token, normalize, insert with `ON CONFLICT DO NOTHING` on `(instance_id, event_id)`, fan out new rows: failures into `errors` via `collector.store_error` (deduped by execution id), `n8n.audit.*` to `audit.record`, all to the `n8n_event` WebSocket topic.
ON FAILURE: malformed body is counted as rejected and still `202`; a consumer exception is logged, never returned.

READS: `GET /api/n8n/events` (filters, workspace-scoped like Errors), `GET /api/n8n/events/summary`, Activity view.

## Not done

- Outbound export (Slack, syslog) of the stored stream: the ROADMAP item stays half-open.
- Capability record (CE WS-2) is not ported yet; the source modal uses a live probe instead. When WS-2 lands here the probe result should come from the capability record.
- Retention: `n8n_events` grows unbounded. Add a prune (30 days default) with the next migration.
- CE port: the ingest, the errors fan-out and the Activity view are CE-shaped; the destination registration (write side) stays Enterprise per the control-plane rule.
