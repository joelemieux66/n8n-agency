-- 030_rollback.sql: drops the template bundle columns. Members and table schemas captured
-- in versions, and the member copies' state on links, are lost; member workflows already
-- deployed stay on the instances as ordinary workflows.

ALTER TABLE promotion_run_items DROP COLUMN IF EXISTS seq;
DROP SEQUENCE IF EXISTS promotion_run_items_seq_seq;
ALTER TABLE template_links DROP COLUMN IF EXISTS bundle_state;
ALTER TABLE workflow_templates DROP COLUMN IF EXISTS bundle;
ALTER TABLE workflow_template_versions DROP COLUMN IF EXISTS tables;
ALTER TABLE workflow_template_versions DROP COLUMN IF EXISTS members;

DELETE FROM schema_migrations WHERE version = '030';
