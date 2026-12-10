-- n8n log-streaming events pushed into AGD (WS-3). One row per delivered event;
-- (instance_id, event_id) dedups n8n's retries.
CREATE TABLE IF NOT EXISTS n8n_events (
    id BIGSERIAL PRIMARY KEY,
    instance_id TEXT NOT NULL DEFAULT '',
    event_id TEXT NOT NULL,
    event_name TEXT NOT NULL,
    ts TEXT NOT NULL DEFAULT agd_now(),
    received_at TEXT NOT NULL DEFAULT agd_now(),
    workflow_id TEXT NOT NULL DEFAULT '',
    execution_id TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_n8n_events_dedup ON n8n_events (instance_id, event_id);
CREATE INDEX IF NOT EXISTS idx_n8n_events_recent ON n8n_events (instance_id, received_at DESC);
CREATE INDEX IF NOT EXISTS idx_n8n_events_name ON n8n_events (event_name, received_at DESC);
