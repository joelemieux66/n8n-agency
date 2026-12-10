-- Login spec phase 2: org SSO. Pending SSO logins (IdP asserted, not provisioned) and the last IdP test.

CREATE TABLE IF NOT EXISTS sso_pending (
    org_id TEXT NOT NULL REFERENCES orgs(id),
    email TEXT NOT NULL,
    idp_id TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT '',
    groups_json TEXT NOT NULL DEFAULT '[]',
    attempts INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL DEFAULT agd_now(),
    last_seen_at TEXT NOT NULL DEFAULT agd_now(),
    PRIMARY KEY (org_id, email)
);

ALTER TABLE idps ADD COLUMN IF NOT EXISTS last_test_json TEXT;
