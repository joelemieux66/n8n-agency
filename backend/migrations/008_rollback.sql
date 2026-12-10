-- Rollback for 008_n8n_events.sql (documentation only, never auto-run).
DROP INDEX IF EXISTS idx_n8n_events_name;
DROP INDEX IF EXISTS idx_n8n_events_recent;
DROP INDEX IF EXISTS idx_n8n_events_dedup;
DROP TABLE IF EXISTS n8n_events;
