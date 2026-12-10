-- Workflow templates, instance groups and fan-out rollouts.
--
-- A template is a versioned, published copy of one source workflow. A rollout
-- deploys one template version to many instances (picked one by one or through
-- groups). Every deployed copy is linked to its template; the link records the
-- version it got, the credential map used for that instance, and the latest
-- sync status (in_sync, modified, update_available, diverged, missing), so
-- local edits on a copy stay visible against the template.
--
-- Writes to n8n go through promotion_runs (004), so a rollout target rolls back
-- with the promotion rollback.

CREATE TABLE IF NOT EXISTS instance_groups (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT agd_now(),
    UNIQUE (org_id, name)
);

CREATE TABLE IF NOT EXISTS instance_group_members (
    group_id TEXT NOT NULL REFERENCES instance_groups(id) ON DELETE CASCADE,
    instance_id TEXT NOT NULL,
    PRIMARY KEY (group_id, instance_id)
);
CREATE INDEX IF NOT EXISTS idx_instance_group_members_instance ON instance_group_members (instance_id);

CREATE TABLE IF NOT EXISTS workflow_templates (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source_instance_id TEXT NOT NULL,
    source_workflow_id TEXT NOT NULL,
    latest_version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    updated_at TEXT NOT NULL DEFAULT agd_now()
);
CREATE INDEX IF NOT EXISTS idx_workflow_templates_org ON workflow_templates (org_id);

CREATE TABLE IF NOT EXISTS workflow_template_versions (
    id TEXT PRIMARY KEY,
    template_id TEXT NOT NULL REFERENCES workflow_templates(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    -- The workflow as exported from the source, read-only fields stripped.
    definition TEXT NOT NULL,
    -- sha256 of the canonical form (see n8n_templates/fingerprint.py).
    fingerprint TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT agd_now(),
    UNIQUE (template_id, version)
);

CREATE TABLE IF NOT EXISTS template_links (
    id TEXT PRIMARY KEY,
    template_id TEXT NOT NULL REFERENCES workflow_templates(id) ON DELETE CASCADE,
    instance_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    -- source credential id -> target credential id, as used for this instance.
    cred_map TEXT NOT NULL DEFAULT '{}',
    deployed_fingerprint TEXT NOT NULL DEFAULT '',
    -- The copy as n8n stored it right after the last deploy (n8n normalises some
    -- settings on write); local changes are measured against this.
    baseline TEXT NOT NULL DEFAULT '',
    -- A pinned copy is allowed to differ and is skipped by rollouts.
    pinned BOOLEAN NOT NULL DEFAULT FALSE,
    -- unknown | in_sync | modified | update_available | diverged | missing | error
    status TEXT NOT NULL DEFAULT 'unknown',
    change_count INTEGER NOT NULL DEFAULT 0,
    status_detail TEXT NOT NULL DEFAULT '{}',
    checked_at TEXT,
    deployed_at TEXT NOT NULL DEFAULT agd_now(),
    UNIQUE (template_id, instance_id)
);
CREATE INDEX IF NOT EXISTS idx_template_links_instance ON template_links (instance_id);

CREATE TABLE IF NOT EXISTS template_rollouts (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL DEFAULT 'default',
    template_id TEXT NOT NULL REFERENCES workflow_templates(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    -- running | completed | halted | rolled_back | partially_rolled_back
    status TEXT NOT NULL DEFAULT 'running',
    options TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT agd_now(),
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_template_rollouts_created ON template_rollouts (created_at DESC);

CREATE TABLE IF NOT EXISTS template_rollout_targets (
    id TEXT PRIMARY KEY,
    rollout_id TEXT NOT NULL REFERENCES template_rollouts(id) ON DELETE CASCADE,
    instance_id TEXT NOT NULL,
    instance_name TEXT NOT NULL DEFAULT '',
    pos INTEGER NOT NULL DEFAULT 0,
    -- pending | running | succeeded | failed | skipped | rolled_back
    status TEXT NOT NULL DEFAULT 'pending',
    -- created | updated | merged | none
    action TEXT NOT NULL DEFAULT 'none',
    promotion_run_id TEXT NOT NULL DEFAULT '',
    workflow_id TEXT NOT NULL DEFAULT '',
    activated BOOLEAN NOT NULL DEFAULT FALSE,
    unmapped TEXT NOT NULL DEFAULT '[]',
    message TEXT NOT NULL DEFAULT '',
    -- The link as it was before this target was written, restored on rollback.
    prev_link TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_template_rollout_targets_rollout ON template_rollout_targets (rollout_id, pos);
