-- Ticket sink: one row per error group filed as a PSA ticket.
-- group_key = instance|workflow|node|error_type; closed_ticket_ids is a JSON list (re-arm history).

CREATE TABLE IF NOT EXISTS ticket_sink_state (
    group_key         TEXT PRIMARY KEY,
    instance_id       TEXT NOT NULL DEFAULT '',
    workflow_id       TEXT NOT NULL DEFAULT '',
    workflow_name     TEXT NOT NULL DEFAULT '',
    node_name         TEXT NOT NULL DEFAULT '',
    error_type        TEXT NOT NULL DEFAULT '',
    psa_ticket_id     INTEGER NOT NULL,
    ticket_number     INTEGER,
    occurrences       INTEGER NOT NULL DEFAULT 1,
    last_replied_at   TEXT,
    created_at        TEXT NOT NULL DEFAULT agd_now(),
    updated_at        TEXT NOT NULL DEFAULT agd_now(),
    closed_ticket_ids TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_ticket_sink_updated ON ticket_sink_state(updated_at DESC);
