-- Restart count and start time per worker, where the runtime reports them (Kubernetes pods).
ALTER TABLE worker_samples ADD COLUMN IF NOT EXISTS restarts INTEGER;
ALTER TABLE worker_samples ADD COLUMN IF NOT EXISTS started_at BIGINT;
