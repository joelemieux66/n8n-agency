-- Login spec phase 4: cloud mode. The org a user lands on, personal orgs, trial expiry.

ALTER TABLE users ADD COLUMN IF NOT EXISTS last_org_id TEXT;
ALTER TABLE orgs ADD COLUMN IF NOT EXISTS personal_user_id TEXT;
ALTER TABLE orgs ADD COLUMN IF NOT EXISTS trial_ends_at TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS ux_orgs_personal_user ON orgs (personal_user_id) WHERE personal_user_id IS NOT NULL;
