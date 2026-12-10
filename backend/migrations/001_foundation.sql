-- 001_foundation.sql
-- AGDEnterprise Phase 0 foundation schema.
--
-- Creates the 13 feature tables underpinning multi-tenancy, cost tracking,
-- error intelligence, BCRD, model routing, identity, and observability
-- integrations. All tables default to tenant_id='default' so a single-tenant
-- install upgrades cleanly with no data migration for this scope (that's
-- handled separately by data_migrate_legacy.py for inherited JSON state).
--
-- Every table uses TEXT PRIMARY KEY except execution_costs and audit_log,
-- which use AUTOINCREMENT because they are append-only high-volume streams
-- where opaque IDs provide no value.
--
-- All indexes targeted at known query hotpaths; SQLite does full scans
-- without them at any real scale.

CREATE TABLE IF NOT EXISTS tenants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT UNIQUE NOT NULL,
    plan TEXT NOT NULL DEFAULT 'free',          -- free|pro|business|enterprise
    license_key TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    settings_json TEXT DEFAULT '{}'             -- white-label branding overrides
);

CREATE TABLE IF NOT EXISTS instances (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT 'n8n',
    adapter_config_json TEXT DEFAULT '{}',      -- encrypted creds + platform settings
    color TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    FOREIGN KEY (tenant_id) REFERENCES tenants(id)
);

CREATE TABLE IF NOT EXISTS execution_costs (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    instance_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    workflow_name TEXT NOT NULL DEFAULT '',
    execution_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    recorded_at TEXT NOT NULL DEFAULT agd_now(),
    UNIQUE(instance_id, execution_id, model)    -- idempotent: retries/webhooks can't double-count
);

CREATE TABLE IF NOT EXISTS error_patterns (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    fingerprint TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    sample_error_id INTEGER,
    pattern_label TEXT DEFAULT '',
    UNIQUE(tenant_id, fingerprint)
);

CREATE TABLE IF NOT EXISTS bcrd_backups (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    instance_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    backup_type TEXT NOT NULL DEFAULT 'manual', -- manual|scheduled
    status TEXT NOT NULL DEFAULT 'pending',     -- pending|running|completed|failed
    manifest_json TEXT DEFAULT '{}',
    storage_path TEXT DEFAULT '',
    size_bytes INTEGER DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    completed_at TEXT DEFAULT NULL,
    error TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS bcrd_schedules (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    instance_id TEXT NOT NULL,
    cron_expr TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT DEFAULT NULL,
    next_run_at TEXT DEFAULT NULL,
    retention_days INTEGER NOT NULL DEFAULT 30
);

CREATE TABLE IF NOT EXISTS bcrd_deployments (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    source_instance_id TEXT NOT NULL,
    target_instance_id TEXT NOT NULL,
    workflow_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',     -- pending|running|completed|failed
    created_at TEXT NOT NULL DEFAULT agd_now(),
    completed_at TEXT DEFAULT NULL,
    log_text TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS model_routing_profiles (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 0,
    rules_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    username TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    display_name TEXT DEFAULT '',
    role TEXT NOT NULL DEFAULT 'viewer',        -- viewer|operator|admin|superadmin
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    mfa_secret TEXT DEFAULT NULL,               -- TOTP secret (Fernet-encrypted)
    mfa_enabled INTEGER NOT NULL DEFAULT 0,
    email_verified INTEGER NOT NULL DEFAULT 0,
    password_reset_token TEXT DEFAULT NULL,
    password_reset_expires_at TEXT DEFAULT NULL,
    failed_login_count INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT DEFAULT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    last_login_at TEXT DEFAULT NULL,
    UNIQUE(tenant_id, username),
    UNIQUE(tenant_id, email)
);

CREATE TABLE IF NOT EXISTS secrets (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    encrypted_value TEXT NOT NULL,
    description TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT agd_now(),
    updated_at TEXT NOT NULL DEFAULT agd_now(),
    UNIQUE(tenant_id, name)
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,                        -- opaque session id; backs refresh-token revocation
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL,
    refresh_token_hash TEXT NOT NULL,           -- sha256 of refresh token; raw token never stored
    user_agent TEXT DEFAULT '',
    ip_address TEXT DEFAULT '',
    issued_at TEXT NOT NULL DEFAULT agd_now(),
    expires_at TEXT NOT NULL,
    revoked_at TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL,                      -- ownership/audit
    name TEXT NOT NULL,                         -- human label
    key_prefix TEXT NOT NULL,                   -- first 8 chars, searchable for support
    key_hash TEXT NOT NULL,                     -- sha256 of full key
    scopes_json TEXT NOT NULL DEFAULT '[]',     -- ["read:workflows", "write:instances", ...]
    last_used_at TEXT DEFAULT NULL,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    expires_at TEXT DEFAULT NULL,
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS audit_log (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    actor_type TEXT NOT NULL,                   -- user | api_key | system
    actor_id TEXT NOT NULL,
    action TEXT NOT NULL,                       -- instance.create, backup.restore, license.activate
    resource_type TEXT NOT NULL,                -- instance | workflow | backup | user | tenant | license
    resource_id TEXT NOT NULL,
    metadata_json TEXT DEFAULT '{}',
    ip_address TEXT DEFAULT '',
    occurred_at TEXT NOT NULL DEFAULT agd_now()
);

CREATE TABLE IF NOT EXISTS integrations (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    kind TEXT NOT NULL,                         -- observability | ticketing | notification
    provider TEXT NOT NULL,                     -- langsmith | langfuse | helicone | linear | slack | ...
    config_json TEXT NOT NULL DEFAULT '{}',     -- Fernet-encrypted API keys + provider settings
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    updated_at TEXT NOT NULL DEFAULT agd_now(),
    UNIQUE(tenant_id, provider)
);

-- Indexes (query hotpaths — SQLite will full-scan without these at any real scale)
CREATE INDEX IF NOT EXISTS idx_instances_tenant         ON instances(tenant_id);
CREATE INDEX IF NOT EXISTS idx_costs_tenant_time        ON execution_costs(tenant_id, recorded_at);
CREATE INDEX IF NOT EXISTS idx_costs_workflow           ON execution_costs(instance_id, workflow_id);
CREATE INDEX IF NOT EXISTS idx_patterns_tenant_last     ON error_patterns(tenant_id, last_seen);
CREATE INDEX IF NOT EXISTS idx_backups_tenant_instance  ON bcrd_backups(tenant_id, instance_id);
CREATE INDEX IF NOT EXISTS idx_schedules_next_run       ON bcrd_schedules(enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_deployments_tenant       ON bcrd_deployments(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_users_tenant             ON users(tenant_id);
CREATE INDEX IF NOT EXISTS idx_sessions_user            ON sessions(user_id, expires_at);
CREATE INDEX IF NOT EXISTS idx_apikeys_prefix           ON api_keys(key_prefix);
CREATE INDEX IF NOT EXISTS idx_audit_tenant_time        ON audit_log(tenant_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_integrations_tenant_kind ON integrations(tenant_id, kind);

-- Seed the 'default' tenant so single-tenant installs work out of the box.
-- Idempotent: ON CONFLICT DO NOTHING is a no-op on rerun.
INSERT INTO tenants (id, name, slug, plan)
VALUES ('default', 'Default', 'default', 'free')
ON CONFLICT (id) DO NOTHING;
