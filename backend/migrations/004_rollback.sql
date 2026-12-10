-- 004_rollback.sql
--
-- Drops the promotion run ledger. Past promotions lose their rollback
-- snapshots; the n8n instances themselves are untouched.

DROP INDEX IF EXISTS idx_promotion_run_items_run;
DROP INDEX IF EXISTS idx_promotion_runs_created;

DROP TABLE IF EXISTS promotion_run_items;
DROP TABLE IF EXISTS promotion_runs;

DELETE FROM schema_migrations WHERE version = '004';
