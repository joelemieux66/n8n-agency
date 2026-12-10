-- Structured triage report on a LangGraph run. JSON text of the error-triage
-- agent's TriageReport (severity, category, diagnoses with fixes, next steps);
-- empty for agents that only write prose. The Errors view renders it directly.

ALTER TABLE langgraph_runs ADD COLUMN IF NOT EXISTS report TEXT NOT NULL DEFAULT '';
