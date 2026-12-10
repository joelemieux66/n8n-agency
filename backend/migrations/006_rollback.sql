-- 006_rollback.sql
--
-- Drops the module install audit trail. Installed modules keep working; only
-- the record of who approved what is lost.

DROP TABLE IF EXISTS module_installs;

DELETE FROM schema_migrations WHERE version = '006';
