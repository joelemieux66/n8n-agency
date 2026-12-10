-- Template bundles (docs/specs/2026-12-08-template-bundles.md, phases 1 to 3).
--
-- A template version captures the workflows its root workflow calls (Execute Workflow,
-- Call n8n Workflow tool), optionally its error workflow, and the schema of the Data
-- Tables its nodes use. A deployed copy records, per member, the workflow it became on
-- that instance, so ids can be rewritten per copy and every member is checked for drift.
--
-- versions.members: [{key (source workflow id), role sub|error, name, definition, fingerprint}]
-- versions.tables:  [{key (source table id), name, columns: [{name, type, index}]}]
-- templates.bundle: {include_subworkflows: bool, error_workflow: instance|bundle|none}
-- links.bundle_state: {members: {key: {workflow_id, deployed_fingerprint, baseline, name}},
--                      tables: {source table id: target table id}}
--
-- A template with no members and no tables deploys exactly as before.

ALTER TABLE workflow_template_versions ADD COLUMN IF NOT EXISTS members TEXT NOT NULL DEFAULT '[]';
ALTER TABLE workflow_template_versions ADD COLUMN IF NOT EXISTS tables TEXT NOT NULL DEFAULT '[]';
ALTER TABLE workflow_templates ADD COLUMN IF NOT EXISTS bundle TEXT NOT NULL DEFAULT '{}';
ALTER TABLE template_links ADD COLUMN IF NOT EXISTS bundle_state TEXT NOT NULL DEFAULT '{}';

-- Promotion run items in the order they were written, so a template bundle's rollback can undo
-- them newest first (the root before the sub-workflows it calls). Item ids are random. Rows
-- written before this migration keep seq NULL: their write order is unknown, and only bundle
-- runs, all written after it, are rolled back in reverse.
CREATE SEQUENCE IF NOT EXISTS promotion_run_items_seq_seq;
ALTER TABLE promotion_run_items ADD COLUMN IF NOT EXISTS seq BIGINT;
ALTER TABLE promotion_run_items ALTER COLUMN seq SET DEFAULT nextval('promotion_run_items_seq_seq');
ALTER SEQUENCE promotion_run_items_seq_seq OWNED BY promotion_run_items.seq;
