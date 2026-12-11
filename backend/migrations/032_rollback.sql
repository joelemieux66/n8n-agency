-- Rollback for 032: drop the org_id foreign keys.
ALTER TABLE workspaces DROP CONSTRAINT IF EXISTS workspaces_org_id_fkey;
ALTER TABLE ingest_tokens DROP CONSTRAINT IF EXISTS ingest_tokens_org_id_fkey;
ALTER TABLE instance_groups DROP CONSTRAINT IF EXISTS instance_groups_org_id_fkey;
ALTER TABLE workflow_templates DROP CONSTRAINT IF EXISTS workflow_templates_org_id_fkey;
ALTER TABLE template_rollouts DROP CONSTRAINT IF EXISTS template_rollouts_org_id_fkey;
