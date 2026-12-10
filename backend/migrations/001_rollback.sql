-- 001_rollback.sql
-- Reverse of 001_foundation.sql. Drops tables in reverse FK-dependency order.
-- Only `instances` declares a FK (-> tenants) today, but we keep a conservative
-- reverse order to make future FK additions safe to roll back.
--
-- NOT invoked automatically by the migration runner. Apply manually only if
-- you need to reset the DB to its pre-001 state; destroys all data.

DROP INDEX IF EXISTS idx_integrations_tenant_kind;
DROP INDEX IF EXISTS idx_audit_tenant_time;
DROP INDEX IF EXISTS idx_apikeys_prefix;
DROP INDEX IF EXISTS idx_sessions_user;
DROP INDEX IF EXISTS idx_users_tenant;
DROP INDEX IF EXISTS idx_deployments_tenant;
DROP INDEX IF EXISTS idx_schedules_next_run;
DROP INDEX IF EXISTS idx_backups_tenant_instance;
DROP INDEX IF EXISTS idx_patterns_tenant_last;
DROP INDEX IF EXISTS idx_costs_workflow;
DROP INDEX IF EXISTS idx_costs_tenant_time;
DROP INDEX IF EXISTS idx_instances_tenant;

DROP TABLE IF EXISTS integrations;
DROP TABLE IF EXISTS audit_log;
DROP TABLE IF EXISTS api_keys;
DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS secrets;
DROP TABLE IF EXISTS users;
DROP TABLE IF EXISTS model_routing_profiles;
DROP TABLE IF EXISTS bcrd_deployments;
DROP TABLE IF EXISTS bcrd_schedules;
DROP TABLE IF EXISTS bcrd_backups;
DROP TABLE IF EXISTS error_patterns;
DROP TABLE IF EXISTS execution_costs;
DROP TABLE IF EXISTS instances;
DROP TABLE IF EXISTS tenants;

DELETE FROM schema_migrations WHERE version = '001';
