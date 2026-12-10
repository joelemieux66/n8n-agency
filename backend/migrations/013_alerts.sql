-- Alert routing: alerts with a lifecycle, owners, destinations, the catch-all,
-- watches, and the outbox that records every delivery. Epoch columns are UTC seconds.

CREATE TABLE IF NOT EXISTS alerts (
    id BIGSERIAL PRIMARY KEY,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'high',
    state TEXT NOT NULL DEFAULT 'open',
    instance_id TEXT NOT NULL DEFAULT '',
    workflow_id TEXT NOT NULL DEFAULT '',
    workflow_name TEXT NOT NULL DEFAULT '',
    dedup_key TEXT NOT NULL,
    finding_id BIGINT,
    title TEXT NOT NULL DEFAULT '',
    opened_at BIGINT NOT NULL,
    last_seen_at BIGINT NOT NULL,
    last_notified_at BIGINT,
    failure_count INTEGER NOT NULL DEFAULT 0,
    last_success_at BIGINT,
    acknowledged_by TEXT,
    acknowledged_at BIGINT,
    snoozed_until BIGINT,
    closed_at BIGINT,
    close_reason TEXT,
    evidence_json TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_open_key ON alerts (dedup_key) WHERE state <> 'closed';
CREATE INDEX IF NOT EXISTS idx_alerts_kind_state ON alerts (kind, state);
CREATE INDEX IF NOT EXISTS idx_alerts_workflow ON alerts (instance_id, workflow_id, opened_at DESC);

CREATE TABLE IF NOT EXISTS workflow_owners (
    id BIGSERIAL PRIMARY KEY,
    instance_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'primary',
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    slack_user_id TEXT NOT NULL DEFAULT '',
    confirmed_by TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_owners_primary
    ON workflow_owners (instance_id, workflow_id) WHERE role = 'primary';
CREATE INDEX IF NOT EXISTS idx_workflow_owners_wf ON workflow_owners (instance_id, workflow_id);

CREATE TABLE IF NOT EXISTS alert_destinations (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    config_encrypted TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    last_delivery_state TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

-- Watches. scope_type: workflow | instance | workspace | fleet. A catch-all row is
-- scope_type 'fleet' with scope_filter 'unowned'.
CREATE TABLE IF NOT EXISTS alert_subscriptions (
    id BIGSERIAL PRIMARY KEY,
    destination_id TEXT NOT NULL REFERENCES alert_destinations(id) ON DELETE CASCADE,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL DEFAULT '',
    scope_filter TEXT NOT NULL DEFAULT '',
    kinds TEXT NOT NULL DEFAULT 'failure,finding,coverage,cost,system',
    min_severity TEXT NOT NULL DEFAULT 'low',
    recoveries BOOLEAN NOT NULL DEFAULT TRUE,
    frequency TEXT NOT NULL DEFAULT 'immediate',
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_subscriptions_dest ON alert_subscriptions (destination_id);

CREATE TABLE IF NOT EXISTS alert_automation_settings (
    instance_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    failure_alerts BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY (instance_id, workflow_id)
);

-- The outbox: one row per transition per recipient, rendered at enqueue.
CREATE TABLE IF NOT EXISTS alert_notifications (
    id BIGSERIAL PRIMARY KEY,
    alert_id BIGINT REFERENCES alerts(id) ON DELETE CASCADE,
    transition TEXT NOT NULL,
    route TEXT NOT NULL,
    subscription_id BIGINT,
    recipient_kind TEXT NOT NULL,
    recipient_key TEXT NOT NULL,
    channel TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    not_before BIGINT NOT NULL,
    last_error TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_notifications_due ON alert_notifications (not_before) WHERE state IN ('pending', 'failed');
CREATE INDEX IF NOT EXISTS idx_alert_notifications_alert ON alert_notifications (alert_id, created_at DESC);
