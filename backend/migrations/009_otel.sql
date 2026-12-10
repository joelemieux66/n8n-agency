-- Observe: OTLP spans pushed by n8n (workflow.execute root + node.execute
-- children) or rebuilt from execution history (origin = 'backfill').
-- Pruned by age and row cap on ingest. *_ns are unix nanoseconds.
CREATE TABLE IF NOT EXISTS otel_spans (
    id                 BIGSERIAL PRIMARY KEY,
    trace_id           TEXT NOT NULL,
    span_id            TEXT NOT NULL,
    parent_id          TEXT NOT NULL DEFAULT '',
    instance_id        TEXT NOT NULL DEFAULT '',
    workflow_id        TEXT NOT NULL DEFAULT '',
    workflow_name      TEXT NOT NULL DEFAULT '',
    execution_id       TEXT NOT NULL DEFAULT '',
    name               TEXT NOT NULL DEFAULT '',
    kind               INTEGER NOT NULL DEFAULT 0,
    start_ns           BIGINT NOT NULL DEFAULT 0,
    end_ns             BIGINT NOT NULL DEFAULT 0,
    status             TEXT NOT NULL DEFAULT '',
    attributes_json    TEXT NOT NULL DEFAULT '{}',
    received_at        TEXT NOT NULL DEFAULT agd_now(),
    -- cost enrichment (n8n run-data token usage)
    model              TEXT,
    tokens_in          INTEGER,
    tokens_out         INTEGER,
    cost_usd           DOUBLE PRECISION,
    cost_source        TEXT,
    price_in_per_mtok  DOUBLE PRECISION,
    price_out_per_mtok DOUBLE PRECISION,
    price_source       TEXT,
    cost_is_estimate   INTEGER,
    priced_at          TEXT,
    -- silent-failure health enrichment
    health_status      TEXT,
    error_type         TEXT,
    error_summary      TEXT,
    http_status        INTEGER,
    output_items       INTEGER,
    input_items        INTEGER,
    node_id            TEXT,
    silent             INTEGER,
    checked_at         TEXT,
    -- NULL/'otlp' = received, 'backfill' = rebuilt from execution history
    origin             TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_otel_spans_unique ON otel_spans (trace_id, span_id);
CREATE INDEX IF NOT EXISTS idx_otel_spans_trace ON otel_spans (trace_id);
CREATE INDEX IF NOT EXISTS idx_otel_spans_instance ON otel_spans (instance_id, start_ns DESC);
CREATE INDEX IF NOT EXISTS idx_otel_spans_node ON otel_spans (node_id, start_ns DESC);
CREATE INDEX IF NOT EXISTS idx_otel_spans_execution ON otel_spans (execution_id, instance_id);
CREATE INDEX IF NOT EXISTS idx_otel_spans_workflow ON otel_spans (workflow_id, start_ns DESC);
CREATE INDEX IF NOT EXISTS idx_otel_spans_received ON otel_spans (received_at);
CREATE INDEX IF NOT EXISTS idx_otel_spans_silent ON otel_spans (trace_id) WHERE silent = 1;

-- Exporter identity (n8n's opaque n8n.instance.id hash) pinned to an AGD instance.
CREATE TABLE IF NOT EXISTS otel_instance_map (
    resource_hash TEXT PRIMARY KEY,
    instance_id   TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT 'learned',
    learned_at    TEXT NOT NULL DEFAULT agd_now()
);
