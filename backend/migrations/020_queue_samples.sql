-- Workers and queues: raw samples per queue-mode instance. Epochs are UTC seconds.
-- NULL counts mean "not read on this path", never zero.

CREATE TABLE IF NOT EXISTS queue_samples (
    instance_id TEXT NOT NULL,
    ts BIGINT NOT NULL,
    source TEXT NOT NULL,
    waiting INTEGER,
    active INTEGER,
    delayed INTEGER,
    failed INTEGER,
    completed INTEGER,
    redis_json TEXT NOT NULL DEFAULT '{}',
    ok BOOLEAN NOT NULL DEFAULT TRUE,
    error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (instance_id, ts, source)
);
CREATE INDEX IF NOT EXISTS idx_queue_samples_ts ON queue_samples (ts);

CREATE TABLE IF NOT EXISTS worker_samples (
    instance_id TEXT NOT NULL,
    ts BIGINT NOT NULL,
    member TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'worker',
    healthy BOOLEAN NOT NULL DEFAULT FALSE,
    ready BOOLEAN NOT NULL DEFAULT FALSE,
    latency_ms REAL,
    error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (instance_id, ts, member)
);
CREATE INDEX IF NOT EXISTS idx_worker_samples_ts ON worker_samples (ts);
