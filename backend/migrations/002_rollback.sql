-- 002_rollback.sql
--
-- This used to be a deliberate no-op: SQLite only gained ALTER TABLE DROP
-- COLUMN in 3.35, and even then not for indexed columns, so rolling 002 back
-- meant the "12-step" table-rebuild dance. Postgres drops columns directly,
-- so the rollback is now real.
--
-- Destructive: the data in these columns goes with them.

DROP INDEX IF EXISTS idx_errors_pattern;
DROP INDEX IF EXISTS idx_errors_tenant_time;

ALTER TABLE errors DROP COLUMN IF EXISTS remediation;
ALTER TABLE errors DROP COLUMN IF EXISTS pattern_id;
ALTER TABLE errors DROP COLUMN IF EXISTS diagnosis_json;
ALTER TABLE errors DROP COLUMN IF EXISTS platform;
ALTER TABLE errors DROP COLUMN IF EXISTS instance_id;
ALTER TABLE errors DROP COLUMN IF EXISTS tenant_id;

DELETE FROM schema_migrations WHERE version = '002';
