-- 005_rollback.sql
--
-- Drops the structured report column. Past error-triage runs keep their
-- markdown in triage_md; only the machine-readable report is lost.

ALTER TABLE langgraph_runs DROP COLUMN IF EXISTS report;

DELETE FROM schema_migrations WHERE version = '005';
