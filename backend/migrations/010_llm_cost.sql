-- LLM Cost: provider billing sources, latest snapshots, history, push devices, alerts.
-- Epoch columns are UTC seconds; created_at/updated_at keep the agd_now() TEXT convention.

CREATE TABLE IF NOT EXISTS llm_cost_sources (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    display_name TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    interval_sec INTEGER NOT NULL DEFAULT 0,
    options_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT agd_now(),
    updated_at TEXT NOT NULL DEFAULT agd_now()
);

-- Latest published snapshot per source plus the last healthy one (re-served stale).
CREATE TABLE IF NOT EXISTS llm_cost_snapshots (
    source_id TEXT PRIMARY KEY,
    current_json TEXT NOT NULL,
    last_good_json TEXT,
    failures INTEGER NOT NULL DEFAULT 0,
    last_duration_ms INTEGER,
    updated_at BIGINT NOT NULL
);

-- One pushed snapshot per (device, source); aggregated server-side.
CREATE TABLE IF NOT EXISTS llm_cost_push (
    device_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    observed_at BIGINT NOT NULL,
    received_at BIGINT NOT NULL,
    PRIMARY KEY (device_id, source_id)
);

CREATE TABLE IF NOT EXISTS llm_cost_devices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    last_seen_at BIGINT,
    last_host TEXT NOT NULL DEFAULT '',
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS llm_cost_quota_samples (
    source_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    bucket_ts BIGINT NOT NULL,
    observed_at BIGINT NOT NULL,
    pct DOUBLE PRECISION,
    used DOUBLE PRECISION,
    lim DOUBLE PRECISION,
    unit TEXT NOT NULL,
    resets_at BIGINT,
    PRIMARY KEY (source_id, scope, label, bucket_ts)
);
CREATE INDEX IF NOT EXISTS idx_llm_cost_quota_ts ON llm_cost_quota_samples (bucket_ts);

CREATE TABLE IF NOT EXISTS llm_cost_spend_samples (
    source_id TEXT NOT NULL,
    spend_window TEXT NOT NULL,
    bucket_ts BIGINT NOT NULL,
    observed_at BIGINT NOT NULL,
    amount DOUBLE PRECISION NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    estimated BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (source_id, spend_window, bucket_ts)
);
CREATE INDEX IF NOT EXISTS idx_llm_cost_spend_ts ON llm_cost_spend_samples (bucket_ts);

-- Health transitions only, not states.
CREATE TABLE IF NOT EXISTS llm_cost_events (
    id BIGSERIAL PRIMARY KEY,
    source_id TEXT NOT NULL,
    at BIGINT NOT NULL,
    health TEXT NOT NULL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_llm_cost_events_at ON llm_cost_events (at DESC);

-- Currently raised alerts, so notifications fire on transitions across restarts.
CREATE TABLE IF NOT EXISTS llm_cost_alert_state (
    alert_key TEXT PRIMARY KEY,
    level TEXT NOT NULL,
    title TEXT NOT NULL,
    since BIGINT NOT NULL
);

-- Module settings (thresholds, MQTT) and small flags, as JSON documents.
CREATE TABLE IF NOT EXISTS llm_cost_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT agd_now()
);

-- Notification route for alert transitions; channels are set by the operator.
INSERT INTO notification_routes (event_class, slack_channel, discord_channel, severity, coalesce_seconds)
VALUES ('llm_cost.alert', '', '', 'warn', 0)
ON CONFLICT (event_class) DO NOTHING;
