-- Rollback for 015_auth.sql (documentation only, never auto-run).
-- Drops the account model. The 001 scaffold tables it replaced are not recreated;
-- nothing read them. Data in these tables is lost.
DROP TABLE IF EXISTS login_attempts;
DROP TABLE IF EXISTS api_keys;
DROP TABLE IF EXISTS recovery_codes;
DROP TABLE IF EXISTS saml_assertion_ids;
DROP TABLE IF EXISTS auth_tokens;
DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS invites;
DROP TABLE IF EXISTS idps;
DROP TABLE IF EXISTS org_domains;
DROP TABLE IF EXISTS memberships;
DROP TABLE IF EXISTS orgs;
DROP TABLE IF EXISTS identities;
DROP TABLE IF EXISTS user_emails;
DROP TABLE IF EXISTS users;
