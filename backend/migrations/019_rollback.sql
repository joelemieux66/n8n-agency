-- Rollback for 019_tenancy.sql (documentation only, never auto-run).
-- Workspaces created after the move exist only in the table; export them before dropping it.
DROP INDEX IF EXISTS idx_messages_org;
DROP INDEX IF EXISTS idx_errors_org;
ALTER TABLE otel_spans DROP COLUMN IF EXISTS org_id;
ALTER TABLE n8n_events DROP COLUMN IF EXISTS org_id;
ALTER TABLE messages DROP COLUMN IF EXISTS org_id;
ALTER TABLE errors DROP COLUMN IF EXISTS org_id;
DROP TABLE IF EXISTS ingest_tokens;
DROP TABLE IF EXISTS workspaces;
