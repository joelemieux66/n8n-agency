-- Rollback for 010_llm_cost.sql (documentation only, never auto-run).
DELETE FROM notification_routes WHERE event_class = 'llm_cost.alert';
DROP TABLE IF EXISTS llm_cost_settings;
DROP TABLE IF EXISTS llm_cost_alert_state;
DROP INDEX IF EXISTS idx_llm_cost_events_at;
DROP TABLE IF EXISTS llm_cost_events;
DROP INDEX IF EXISTS idx_llm_cost_spend_ts;
DROP TABLE IF EXISTS llm_cost_spend_samples;
DROP INDEX IF EXISTS idx_llm_cost_quota_ts;
DROP TABLE IF EXISTS llm_cost_quota_samples;
DROP TABLE IF EXISTS llm_cost_devices;
DROP TABLE IF EXISTS llm_cost_push;
DROP TABLE IF EXISTS llm_cost_snapshots;
DROP TABLE IF EXISTS llm_cost_sources;
