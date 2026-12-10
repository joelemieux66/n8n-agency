-- 007_workspace_scope.sql
--
-- Phase 0 of the workspaces spec: the scope an agent run was started under.
-- Every other scoped table reaches its workspace through an instance id;
-- langgraph_runs has none, so it carries the scope itself.
--
-- Existing rows predate workspaces and are backfilled to 'default', which is
-- where every instance starts.

ALTER TABLE langgraph_runs ADD COLUMN IF NOT EXISTS workspace_id TEXT NOT NULL DEFAULT '';

UPDATE langgraph_runs SET workspace_id = 'default' WHERE workspace_id = '';

CREATE INDEX IF NOT EXISTS idx_langgraph_runs_workspace
    ON langgraph_runs (workspace_id, created_at DESC);
