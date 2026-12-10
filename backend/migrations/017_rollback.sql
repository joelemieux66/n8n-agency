-- Rollback for 017_saml.sql (documentation only, never auto-run).
DROP INDEX IF EXISTS idx_saml_assertion_ids_seen;
DROP INDEX IF EXISTS idx_sessions_idp_name_id;
ALTER TABLE sessions DROP COLUMN IF EXISTS idp_session_index;
ALTER TABLE sessions DROP COLUMN IF EXISTS idp_name_id;
