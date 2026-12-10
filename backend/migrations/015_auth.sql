-- 015_auth.sql
--
-- Accounts, orgs, memberships, IdPs, sessions and API keys for the login spec
-- (docs/specs/2026-10-24-login-and-auth.md, section 8). Phase 0: schema only.
--
-- Replaces the unused users / sessions / api_keys scaffold from 001. Each drop
-- is guarded: the legacy shape is detected by a column the new table lacks,
-- and a legacy table holding rows aborts the migration with the count.

DO $$
DECLARE n BIGINT;
BEGIN
    IF to_regclass('public.users') IS NOT NULL AND EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'users' AND column_name = 'username'
    ) THEN
        EXECUTE 'SELECT count(*) FROM users' INTO n;
        IF n > 0 THEN
            RAISE EXCEPTION '015_auth: legacy users table holds % rows; export them before upgrading', n;
        END IF;
        EXECUTE 'DROP TABLE users';
    END IF;

    IF to_regclass('public.sessions') IS NOT NULL AND EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'sessions' AND column_name = 'refresh_token_hash'
    ) THEN
        EXECUTE 'SELECT count(*) FROM sessions' INTO n;
        IF n > 0 THEN
            RAISE EXCEPTION '015_auth: legacy sessions table holds % rows; export them before upgrading', n;
        END IF;
        EXECUTE 'DROP TABLE sessions';
    END IF;

    IF to_regclass('public.api_keys') IS NOT NULL AND EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'api_keys' AND column_name = 'user_id'
    ) THEN
        EXECUTE 'SELECT count(*) FROM api_keys' INTO n;
        IF n > 0 THEN
            RAISE EXCEPTION '015_auth: legacy api_keys table holds % rows; export them before upgrading', n;
        END IF;
        EXECUTE 'DROP TABLE api_keys';
    END IF;
END $$;

-- One person. Identified by the primary row in user_emails.
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',          -- active|disabled|pending_verification
    mfa_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    mfa_secret_enc TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    last_login_at TEXT
);

-- Normalized addresses. One primary per user; aliases are retired primaries and keep resolving.
CREATE TABLE IF NOT EXISTS user_emails (
    email TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL,                             -- primary|alias
    verified_at TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_user_emails_primary ON user_emails (user_id) WHERE kind = 'primary';
CREATE INDEX IF NOT EXISTS idx_user_emails_user ON user_emails (user_id);

-- One way a user authenticates. password_hash is argon2id, or pbkdf2_sha256$<iter>$<salt>$<hex> until rehash.
-- subject is the provider's stable id; for password it is the user_id so (provider, subject) stays unique.
CREATE TABLE IF NOT EXISTS identities (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    provider TEXT NOT NULL,                         -- password|google|microsoft|github|<idp_id>
    subject TEXT NOT NULL,                          -- provider subject; user_id for password
    password_hash TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    last_used_at TEXT,
    UNIQUE (provider, subject)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_identities_password ON identities (user_id) WHERE provider = 'password';
CREATE INDEX IF NOT EXISTS idx_identities_user ON identities (user_id);

-- Tenant and billing boundary.
CREATE TABLE IF NOT EXISTS orgs (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    plan TEXT NOT NULL DEFAULT 'trial',             -- 'license' = plan from the license key (local mode)
    sso_mode TEXT NOT NULL DEFAULT 'off',           -- off|optional|required
    sso_breakglass_owners BOOLEAN NOT NULL DEFAULT TRUE,
    mfa_required BOOLEAN NOT NULL DEFAULT FALSE,
    session_idle_sec INTEGER,
    session_max_sec INTEGER,
    default_workspace_roles_json TEXT NOT NULL DEFAULT '{}',
    billing_customer_id TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS memberships (
    org_id TEXT NOT NULL REFERENCES orgs(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    org_role TEXT NOT NULL,                         -- owner|admin|member|billing
    workspace_roles_json TEXT NOT NULL DEFAULT '{}',-- {"<workspace_id>|*": "viewer|operator|admin"}
    managed_by TEXT NOT NULL DEFAULT 'admin',       -- admin|idp
    created_at TEXT NOT NULL DEFAULT agd_now(),
    ended_at TEXT,
    PRIMARY KEY (org_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_memberships_user ON memberships (user_id);

-- Email domains an org proved it controls (DNS TXT _agd-verify.<domain>).
CREATE TABLE IF NOT EXISTS org_domains (
    org_id TEXT NOT NULL REFERENCES orgs(id),
    domain TEXT NOT NULL,
    verify_token TEXT NOT NULL,
    verified_at TEXT,
    auto_join TEXT NOT NULL DEFAULT 'off',          -- off|request|join
    created_at TEXT NOT NULL DEFAULT agd_now(),
    PRIMARY KEY (org_id, domain)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_org_domains_verified ON org_domains (domain) WHERE verified_at IS NOT NULL;

-- An org's OIDC or SAML provider. Protocol settings in config_json; secrets as $refs, never inline.
CREATE TABLE IF NOT EXISTS idps (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    kind TEXT NOT NULL,                             -- oidc|saml
    display_name TEXT NOT NULL DEFAULT '',
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    config_json TEXT NOT NULL DEFAULT '{}',
    attribute_map_json TEXT NOT NULL DEFAULT '{}',
    group_role_map_json TEXT NOT NULL DEFAULT '[]',
    jit_provisioning BOOLEAN NOT NULL DEFAULT FALSE,
    allow_idp_initiated BOOLEAN NOT NULL DEFAULT FALSE,
    rp_logout BOOLEAN NOT NULL DEFAULT FALSE,
    last_test_ok_at TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    updated_at TEXT NOT NULL DEFAULT agd_now()
);
CREATE INDEX IF NOT EXISTS idx_idps_org ON idps (org_id);

CREATE TABLE IF NOT EXISTS invites (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    email TEXT NOT NULL,
    org_role TEXT NOT NULL,
    workspace_roles_json TEXT NOT NULL DEFAULT '{}',
    token_hash TEXT NOT NULL UNIQUE,
    invited_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    expires_at TEXT NOT NULL,
    accepted_at TEXT,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_invites_org ON invites (org_id, email);

-- Server-side session behind the opaque cookie; id = sha256(cookie value).
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    active_org_id TEXT,
    auth_method TEXT NOT NULL,                      -- password|google|microsoft|github|oidc|saml
    idp_id TEXT,
    assurance TEXT NOT NULL,                        -- password|mfa|sso
    fresh_until TEXT NOT NULL,
    ip TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT agd_now(),
    last_seen_at TEXT NOT NULL DEFAULT agd_now(),
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    revoked_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions (user_id, created_at DESC);

-- Single-use tokens: email verify, password reset, email change, pre-login state.
CREATE TABLE IF NOT EXISTS auth_tokens (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    user_id TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    expires_at TEXT NOT NULL,
    used_at TEXT
);

CREATE TABLE IF NOT EXISTS saml_assertion_ids (
    id TEXT PRIMARY KEY,
    idp_id TEXT NOT NULL,
    seen_at TEXT NOT NULL DEFAULT agd_now()
);

CREATE TABLE IF NOT EXISTS recovery_codes (
    user_id TEXT NOT NULL REFERENCES users(id),
    code_hash TEXT NOT NULL,
    used_at TEXT,
    PRIMARY KEY (user_id, code_hash)
);

-- Public API keys, per org. key_hash = sha256(raw); the raw key is never stored.
CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    owner_user_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    key_prefix TEXT NOT NULL DEFAULT '',
    key_hash TEXT NOT NULL UNIQUE,
    scopes_json TEXT NOT NULL DEFAULT '["read"]',
    workspace_id TEXT,
    created_at TEXT NOT NULL DEFAULT agd_now(),
    expires_at TEXT,
    last_used_at TEXT,
    disabled_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_api_keys_org ON api_keys (org_id);

CREATE TABLE IF NOT EXISTS login_attempts (
    email TEXT NOT NULL,
    ip TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL DEFAULT agd_now(),
    ok BOOLEAN NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_attempts ON login_attempts (email, at DESC);

-- Every install has the default org; existing workspaces and instances belong to it.
INSERT INTO orgs (id, slug, name, plan)
VALUES ('default', 'default', 'Default', 'license')
ON CONFLICT (id) DO NOTHING;
