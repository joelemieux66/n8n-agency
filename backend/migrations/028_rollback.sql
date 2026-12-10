-- 028_rollback.sql: drops per-customer parameters; copies keep the values already deployed.

ALTER TABLE template_links DROP COLUMN IF EXISTS params;
ALTER TABLE workflow_templates DROP COLUMN IF EXISTS parameters;

DELETE FROM schema_migrations WHERE version = '028';
