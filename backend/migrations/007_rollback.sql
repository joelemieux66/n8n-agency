-- 007_rollback.sql
--
-- Drops the workspace scope from agent runs. Runs keep working; only the record
-- of which scope each was started under is lost.

DROP INDEX IF EXISTS idx_langgraph_runs_workspace;

ALTER TABLE langgraph_runs DROP COLUMN IF EXISTS workspace_id;

DELETE FROM schema_migrations WHERE version = '007';
