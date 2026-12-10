-- Rows written since the import exist only in these tables. Export them first if they must survive:
-- the import renamed each JSON file to <name>.imported-<date>, and that copy is older.
DROP TABLE IF EXISTS credential_mirrors;
DROP TABLE IF EXISTS module_endpoints;
DROP TABLE IF EXISTS k8s_clusters;
DROP TABLE IF EXISTS docker_hosts;
DROP TABLE IF EXISTS secret_scopes;
DROP TABLE IF EXISTS secret_store;
DROP TABLE IF EXISTS mcp_servers;
DROP TABLE IF EXISTS feature_flags;
DROP TABLE IF EXISTS assistant_settings;
DROP TABLE IF EXISTS app_settings;
DROP TABLE IF EXISTS n8n_instances;
DROP TABLE IF EXISTS state_versions;
