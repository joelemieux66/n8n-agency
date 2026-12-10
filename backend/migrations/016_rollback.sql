-- Rollback for 016_sso.sql (documentation only, never auto-run).
DROP TABLE IF EXISTS sso_pending;
ALTER TABLE idps DROP COLUMN IF EXISTS last_test_json;
