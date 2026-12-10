-- Promotion run ledger: what each promote() run wrote to the target and what
-- was there before, so a run can be rolled back without ever creating a copy.
--
-- One promotion_runs row per non-dry run; one promotion_run_items row per
-- workflow it touched. `snapshot` is the target workflow's full definition as
-- exported before an in-place update (action = replaced), or the definition
-- that was imported (action = created) so a deleted copy stays recoverable.

CREATE TABLE IF NOT EXISTS promotion_runs (
    id TEXT PRIMARY KEY,
    source_instance_id TEXT NOT NULL,
    target_instance_id TEXT NOT NULL,
    source_name TEXT NOT NULL DEFAULT '',
    target_name TEXT NOT NULL DEFAULT '',
    -- completed | rolled_back | partially_rolled_back
    status TEXT NOT NULL DEFAULT 'completed',
    replace_mode BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    rolled_back_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_promotion_runs_created ON promotion_runs(created_at DESC);

CREATE TABLE IF NOT EXISTS promotion_run_items (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES promotion_runs(id) ON DELETE CASCADE,
    source_workflow_id TEXT NOT NULL,
    target_workflow_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    -- created | replaced
    action TEXT NOT NULL,
    snapshot TEXT NOT NULL DEFAULT '{}',
    before_active BOOLEAN NOT NULL DEFAULT FALSE,
    after_active BOOLEAN NOT NULL DEFAULT FALSE,
    rolled_back_at TEXT,
    rollback_error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_promotion_run_items_run ON promotion_run_items(run_id);
