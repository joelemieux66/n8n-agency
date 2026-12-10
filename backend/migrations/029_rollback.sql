-- 029_rollback.sql: drops the one-active-rollout index and the heartbeat column.

DROP INDEX IF EXISTS uq_template_rollouts_one_active;
ALTER TABLE template_rollouts DROP COLUMN IF EXISTS heartbeat_at;

DELETE FROM schema_migrations WHERE version = '029';
