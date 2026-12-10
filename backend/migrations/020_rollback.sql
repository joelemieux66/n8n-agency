-- Rollback for 020_queue_samples.sql (documentation only, never auto-run).
DROP INDEX IF EXISTS idx_worker_samples_ts;
DROP TABLE IF EXISTS worker_samples;
DROP INDEX IF EXISTS idx_queue_samples_ts;
DROP TABLE IF EXISTS queue_samples;
