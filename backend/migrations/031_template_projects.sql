-- Template copies per n8n project.
--
-- A rollout target was an instance; it is now an instance plus, optionally, one of its n8n
-- projects. A template can have one copy per (instance, project), so one customer instance can
-- hold the same template in its Sales and Ops projects. project_id '' is the old behaviour: the
-- copy lives wherever the instance's API key creates workflows (its owner's personal project).
--
-- Groups can hold projects too: a member is an instance, or an instance plus one project.
-- workflow_templates.source_project_id is the project the source workflow lives in, so a
-- rollout can target other projects on the source instance and skip only the source itself.

ALTER TABLE template_links ADD COLUMN IF NOT EXISTS project_id TEXT NOT NULL DEFAULT '';
ALTER TABLE template_links ADD COLUMN IF NOT EXISTS project_name TEXT NOT NULL DEFAULT '';
ALTER TABLE template_links DROP CONSTRAINT IF EXISTS template_links_template_id_instance_id_key;
CREATE UNIQUE INDEX IF NOT EXISTS template_links_target_key
    ON template_links (template_id, instance_id, project_id);

ALTER TABLE template_rollout_targets ADD COLUMN IF NOT EXISTS project_id TEXT NOT NULL DEFAULT '';
ALTER TABLE template_rollout_targets ADD COLUMN IF NOT EXISTS project_name TEXT NOT NULL DEFAULT '';

ALTER TABLE instance_group_members ADD COLUMN IF NOT EXISTS project_id TEXT NOT NULL DEFAULT '';
ALTER TABLE instance_group_members ADD COLUMN IF NOT EXISTS project_name TEXT NOT NULL DEFAULT '';
ALTER TABLE instance_group_members DROP CONSTRAINT IF EXISTS instance_group_members_pkey;
ALTER TABLE instance_group_members ADD PRIMARY KEY (group_id, instance_id, project_id);

ALTER TABLE workflow_templates ADD COLUMN IF NOT EXISTS source_project_id TEXT NOT NULL DEFAULT '';
