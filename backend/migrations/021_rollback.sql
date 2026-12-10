-- 021 rollback: nothing to restore. The cleared values are recomputed from the span attributes
-- by re-ingesting or by re-running genai.cost_updates; the forward change removed a double count.
SELECT 1;
