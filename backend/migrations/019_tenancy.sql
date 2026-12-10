-- Login spec phase 6: hard tenancy. Workspaces move from config.json into Postgres
-- under their org, per-org machine-ingest tokens, org_id on the rows ingest writes.

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '',
    projects_json TEXT NOT NULL DEFAULT '{}',   -- {"<instance_id>": {"id": "<n8n project id>", "name": "..."}}
    seq BIGINT GENERATED ALWAYS AS IDENTITY,    -- creation order: an org's first workspace is its home
    created_at TEXT NOT NULL DEFAULT agd_now(),
    archived_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_workspaces_org ON workspaces (org_id);
INSERT INTO workspaces (id, org_id, name, color) VALUES ('default', 'default', 'Default', '#ff6d5a')
    ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS ingest_tokens (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    kind TEXT NOT NULL,                         -- webhook|otel
    name TEXT NOT NULL,
    token_prefix TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT agd_now(),
    last_used_at TEXT,
    disabled_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_ingest_tokens_org ON ingest_tokens (org_id);

ALTER TABLE errors ADD COLUMN IF NOT EXISTS org_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE messages ADD COLUMN IF NOT EXISTS org_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE n8n_events ADD COLUMN IF NOT EXISTS org_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE otel_spans ADD COLUMN IF NOT EXISTS org_id TEXT NOT NULL DEFAULT 'default';
CREATE INDEX IF NOT EXISTS idx_errors_org ON errors (org_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_org ON messages (org_id, occurred_at DESC);
