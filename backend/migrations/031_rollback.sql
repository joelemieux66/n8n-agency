-- 031_rollback.sql: back to one copy per instance. Copies and group members in a project are
-- deleted (the workflows stay on the instances as ordinary workflows), then the columns go.

DELETE FROM template_links WHERE project_id <> '';
DROP INDEX IF EXISTS template_links_target_key;
ALTER TABLE template_links DROP COLUMN IF EXISTS project_name;
ALTER TABLE template_links DROP COLUMN IF EXISTS project_id;
ALTER TABLE template_links ADD CONSTRAINT template_links_template_id_instance_id_key UNIQUE (template_id, instance_id);

-- A target that wrote a project copy would read as an instance target and could, rolled back, delete
-- the instance's own copy: those rows go with the copies.
DELETE FROM template_rollout_targets WHERE project_id <> '';
ALTER TABLE template_rollout_targets DROP COLUMN IF EXISTS project_name;
ALTER TABLE template_rollout_targets DROP COLUMN IF EXISTS project_id;

DELETE FROM instance_group_members WHERE project_id <> '';
ALTER TABLE instance_group_members DROP CONSTRAINT IF EXISTS instance_group_members_pkey;
ALTER TABLE instance_group_members DROP COLUMN IF EXISTS project_name;
ALTER TABLE instance_group_members DROP COLUMN IF EXISTS project_id;
ALTER TABLE instance_group_members ADD PRIMARY KEY (group_id, instance_id);

ALTER TABLE workflow_templates DROP COLUMN IF EXISTS source_project_id;

DELETE FROM schema_migrations WHERE version = '031';
