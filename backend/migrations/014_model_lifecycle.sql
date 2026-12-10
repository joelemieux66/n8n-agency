-- Model lifecycle: model refs per workflow, the merged deprecation catalog, operator overrides.
-- Epoch columns are UTC seconds; lifecycle dates are ISO YYYY-MM-DD TEXT.

CREATE TABLE IF NOT EXISTS llm_model_refs (
    instance_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT '',
    model_key TEXT NOT NULL,
    workflow_name TEXT NOT NULL DEFAULT '',
    model_raw TEXT NOT NULL DEFAULT '',
    node_names_json TEXT NOT NULL DEFAULT '[]',
    node_types_json TEXT NOT NULL DEFAULT '[]',
    static_seen BOOLEAN NOT NULL DEFAULT FALSE,
    runtime_seen BOOLEAN NOT NULL DEFAULT FALSE,
    http_body BOOLEAN NOT NULL DEFAULT FALSE,
    dynamic BOOLEAN NOT NULL DEFAULT FALSE,
    unresolved BOOLEAN NOT NULL DEFAULT FALSE,
    workflow_active BOOLEAN,
    last_seen_at BIGINT NOT NULL,
    last_called_at BIGINT,
    calls_window INTEGER NOT NULL DEFAULT 0,
    tokens_in_window DOUBLE PRECISION NOT NULL DEFAULT 0,
    tokens_out_window DOUBLE PRECISION NOT NULL DEFAULT 0,
    cost_window DOUBLE PRECISION,
    PRIMARY KEY (instance_id, workflow_id, platform, model_key)
);
CREATE INDEX IF NOT EXISTS idx_llm_model_refs_model ON llm_model_refs (model_key);

-- One row per (platform, model): Azure and Bedrock retire on their own dates.
CREATE TABLE IF NOT EXISTS llm_model_lifecycle (
    catalog_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    model_key TEXT NOT NULL,
    model_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    deprecated_on TEXT,
    retires_on TEXT,
    replacements_json TEXT NOT NULL DEFAULT '[]',
    source_url TEXT NOT NULL DEFAULT '',
    sources_json TEXT NOT NULL DEFAULT '{}',
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_llm_model_lifecycle_key ON llm_model_lifecycle (model_key);

-- Keyed by model only: an override applies on every platform.
CREATE TABLE IF NOT EXISTS llm_lifecycle_overrides (
    model_key TEXT PRIMARY KEY,
    status TEXT,
    deprecated_on TEXT,
    retires_on TEXT,
    replacements_json TEXT,
    ignore BOOLEAN NOT NULL DEFAULT FALSE,
    alias_of TEXT,
    note TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at BIGINT NOT NULL
);
