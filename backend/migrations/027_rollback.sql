-- 027_rollback.sql
--
-- Drops templates, groups and rollouts. Workflows already deployed to n8n stay
-- where they are; they only lose their link to a template. Promotion runs (004)
-- written by rollouts are kept and can still be rolled back from Promote.

DROP TABLE IF EXISTS template_rollout_targets;
DROP TABLE IF EXISTS template_rollouts;
DROP TABLE IF EXISTS template_links;
DROP TABLE IF EXISTS workflow_template_versions;
DROP TABLE IF EXISTS workflow_templates;
DROP TABLE IF EXISTS instance_group_members;
DROP TABLE IF EXISTS instance_groups;

DELETE FROM schema_migrations WHERE version = '027';
