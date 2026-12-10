-- Rollback for 014_model_lifecycle.sql (documentation only, never auto-run).
DROP TABLE IF EXISTS llm_lifecycle_overrides;
DROP INDEX IF EXISTS idx_llm_model_lifecycle_key;
DROP TABLE IF EXISTS llm_model_lifecycle;
DROP INDEX IF EXISTS idx_llm_model_refs_model;
DROP TABLE IF EXISTS llm_model_refs;
