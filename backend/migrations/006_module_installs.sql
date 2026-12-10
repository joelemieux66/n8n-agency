-- Audit trail of community module installs (one row per confirmed install):
-- declared capabilities, scan outcome, who approved, when. Written by
-- backend/modules/modules/installer.py; read by the modules API.

CREATE TABLE IF NOT EXISTS module_installs (
    id                BIGSERIAL PRIMARY KEY,
    module_id         TEXT NOT NULL,
    repo              TEXT NOT NULL DEFAULT '',
    ref               TEXT NOT NULL DEFAULT '',
    resolved_sha      TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT 'null',
    scan_summary      TEXT NOT NULL DEFAULT '',
    scan_max_severity TEXT NOT NULL DEFAULT '',
    approved_by       TEXT NOT NULL DEFAULT '',
    approved_at       TEXT NOT NULL DEFAULT agd_now()
);

CREATE INDEX IF NOT EXISTS idx_module_installs_mod ON module_installs (module_id, approved_at DESC);
