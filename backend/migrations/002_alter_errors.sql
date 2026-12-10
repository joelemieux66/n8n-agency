-- 002_alter_errors.sql
-- Extend the legacy `errors` table with tenant/instance/platform columns and
-- AI-diagnosis fields. Postgres ADD COLUMN IF NOT EXISTS makes this file
-- idempotent on its own; the SQLite runner used to guard it with a PRAGMA
-- table_info check in Python.

ALTER TABLE errors ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE errors ADD COLUMN IF NOT EXISTS instance_id TEXT NOT NULL DEFAULT '';
ALTER TABLE errors ADD COLUMN IF NOT EXISTS platform TEXT NOT NULL DEFAULT 'n8n';
ALTER TABLE errors ADD COLUMN IF NOT EXISTS diagnosis_json TEXT DEFAULT NULL;
ALTER TABLE errors ADD COLUMN IF NOT EXISTS pattern_id TEXT DEFAULT NULL;
ALTER TABLE errors ADD COLUMN IF NOT EXISTS remediation TEXT DEFAULT NULL;

-- Index for tenant-scoped error listings (added now so Phase 2 doesn't have
-- to retrofit one). Inert on single-tenant installs.
CREATE INDEX IF NOT EXISTS idx_errors_tenant_time ON errors(tenant_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_errors_pattern     ON errors(pattern_id);
