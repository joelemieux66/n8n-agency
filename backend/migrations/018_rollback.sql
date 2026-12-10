-- Rollback for 018_cloud.sql (documentation only, never auto-run).
DROP INDEX IF EXISTS ux_orgs_personal_user;
ALTER TABLE orgs DROP COLUMN IF EXISTS trial_ends_at;
ALTER TABLE orgs DROP COLUMN IF EXISTS personal_user_id;
ALTER TABLE users DROP COLUMN IF EXISTS last_org_id;
