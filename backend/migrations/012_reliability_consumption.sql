-- Reliability findings (per-workflow daily history judged against its own past)
-- and the consumption meter (successful executions against a plan allowance).
-- utc_day is a DATE; epoch columns are UTC seconds.

CREATE TABLE IF NOT EXISTS reliability_daily_rollup (
    instance_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    utc_day DATE NOT NULL,
    runs INTEGER NOT NULL DEFAULT 0,
    successes INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    sub_runs INTEGER NOT NULL DEFAULT 0,
    sub_successes INTEGER NOT NULL DEFAULT 0,
    sub_failures INTEGER NOT NULL DEFAULT 0,
    workflow_name TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (instance_id, workflow_id, utc_day)
);
CREATE INDEX IF NOT EXISTS idx_reliability_rollup_day ON reliability_daily_rollup (instance_id, utc_day);

-- The coverage ledger: a day AGD was listening to an instance. Only inside
-- coverage may a missing rollup row be read as zero.
CREATE TABLE IF NOT EXISTS reliability_daily_coverage (
    instance_id TEXT NOT NULL,
    utc_day DATE NOT NULL,
    events_received INTEGER NOT NULL DEFAULT 0,
    counted_runs INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'push',
    PRIMARY KEY (instance_id, utc_day)
);

CREATE TABLE IF NOT EXISTS reliability_findings (
    id BIGSERIAL PRIMARY KEY,
    instance_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    workflow_name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    score DOUBLE PRECISION NOT NULL DEFAULT 0,
    magnitude DOUBLE PRECISION NOT NULL DEFAULT 0,
    first_seen_at BIGINT NOT NULL,
    last_seen_at BIGINT NOT NULL,
    detector_version INTEGER NOT NULL,
    window_start DATE,
    window_end DATE,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (instance_id, workflow_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_reliability_findings_sev ON reliability_findings (severity, score DESC);

CREATE TABLE IF NOT EXISTS reliability_dismissals (
    instance_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    expires_at BIGINT,
    dismissed_severity TEXT,
    dismissed_by TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL,
    PRIMARY KEY (instance_id, workflow_id, kind)
);

CREATE TABLE IF NOT EXISTS reliability_scans (
    id BIGSERIAL PRIMARY KEY,
    started_at BIGINT NOT NULL,
    finished_at BIGINT,
    status TEXT NOT NULL DEFAULT 'running',
    trigger TEXT NOT NULL DEFAULT '',
    summary_json TEXT NOT NULL DEFAULT '{}',
    error_message TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_reliability_scans_started ON reliability_scans (started_at DESC);

-- Consumption meter.
CREATE TABLE IF NOT EXISTS consumption_allowances (
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    allowance_executions BIGINT NOT NULL,
    period_start BIGINT NOT NULL,
    period_days INTEGER NOT NULL,
    baseline_successful BIGINT,
    baseline_as_of BIGINT,
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at BIGINT NOT NULL,
    PRIMARY KEY (scope_type, scope_id)
);

CREATE TABLE IF NOT EXISTS consumption_snapshots (
    instance_id TEXT PRIMARY KEY,
    reporting_status TEXT NOT NULL,
    successful BIGINT,
    total BIGINT,
    failed BIGINT,
    window_start BIGINT,
    window_end BIGINT,
    message TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    synced_at BIGINT NOT NULL,
    good_at BIGINT
);

CREATE TABLE IF NOT EXISTS consumption_buckets (
    instance_id TEXT NOT NULL,
    bucket_start BIGINT NOT NULL,
    bucket_end BIGINT NOT NULL,
    successful BIGINT NOT NULL DEFAULT 0,
    total BIGINT NOT NULL DEFAULT 0,
    failed BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (instance_id, bucket_start)
);
