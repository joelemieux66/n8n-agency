"""Schema, tables, and indexes as produced by backend/migrations.

The schema used to be built by backend.database._init_tables and asserted
against sqlite_master. It now comes from the numbered migrations, so these
tests read Postgres catalogs instead. The intent is unchanged: the expected
table set is spelled out so schema drift fails loudly rather than silently.
"""


# Tables owned by the migrations. A new table belongs in this list.
MIGRATION_TABLES = {
    "queue_samples", "worker_samples",
    # Templates, groups and rollouts (migration 027).
    "instance_groups", "instance_group_members", "workflow_templates", "workflow_template_versions",
    "template_links", "template_rollouts", "template_rollout_targets",
    # State stores (migration 026).
    "state_versions", "n8n_instances", "app_settings", "assistant_settings", "feature_flags", "mcp_servers",
    "secret_store", "secret_scopes", "docker_hosts", "k8s_clusters", "module_endpoints", "credential_mirrors",
    "agent_runs",
    "alert_automation_settings",
    "alert_destinations",
    "alert_notifications",
    "alert_subscriptions",
    "alerts",
    "api_keys",
    "audit_log",
    "auth_tokens",
    "bcrd_backups",
    "bcrd_deployments",
    "bcrd_schedules",
    "consumption_allowances",
    "consumption_buckets",
    "consumption_snapshots",
    "error_patterns",
    "errors",
    "execution_costs",
    "health_checks",
    "identities",
    "idps",
    "ingest_tokens",
    "instances",
    "integrations",
    "invites",
    "knowledge_sources",
    "langgraph_runs",
    "llm_cost_alert_state",
    "llm_cost_devices",
    "llm_cost_events",
    "llm_cost_push",
    "llm_cost_quota_samples",
    "llm_cost_settings",
    "llm_cost_snapshots",
    "llm_cost_sources",
    "llm_cost_spend_samples",
    "llm_lifecycle_overrides",
    "llm_model_lifecycle",
    "llm_model_refs",
    "login_attempts",
    "memberships",
    "messages",
    "metric_snapshots",
    "model_routing_profiles",
    "module_installs",
    "n8n_events",
    "note_links",
    "notes_fts",
    "notes_meta",
    "notification_routes",
    "org_domains",
    "orgs",
    "otel_instance_map",
    "otel_spans",
    "promotion_run_items",
    "promotion_runs",
    "recovery_codes",
    "reliability_daily_coverage",
    "reliability_daily_rollup",
    "reliability_dismissals",
    "reliability_findings",
    "reliability_scans",
    "research_jobs",
    "saml_assertion_ids",
    "schema_migrations",
    "secrets",
    "sessions",
    "sso_pending",
    "tenants",
    "ticket_sink_state",
    "user_emails",
    "users",
    "workspaces",
    "workflow_owners",
}

# Created on first use by application code rather than by a migration, so it
# may or may not exist depending on what else ran. Anything outside these two
# sets is drift.
RUNTIME_TABLES = {"telemetry_events"}


async def _tables(db) -> set[str]:
    return {
        r["tablename"]
        for r in await db.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    }


class TestSchema:
    """The migrated schema."""

    async def test_init_creates_errors_table(self, test_db):
        assert "errors" in await _tables(test_db)

    async def test_init_creates_health_checks_table(self, test_db):
        assert "health_checks" in await _tables(test_db)

    async def test_init_creates_indexes(self, test_db):
        indexes = {
            r["indexname"]
            for r in await test_db.fetch(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
            )
        }
        assert "idx_errors_occurred" in indexes
        assert "idx_errors_workflow" in indexes
        assert "idx_health_endpoint" in indexes

    async def test_schema_matches_the_declared_table_set(self, test_db):
        """Drift guard: a new migration table belongs in MIGRATION_TABLES."""
        actual = await _tables(test_db)
        assert MIGRATION_TABLES <= actual, f"missing: {sorted(MIGRATION_TABLES - actual)}"
        assert not (actual - MIGRATION_TABLES - RUNTIME_TABLES), (
            f"undeclared tables: {sorted(actual - MIGRATION_TABLES - RUNTIME_TABLES)}"
        )

    async def test_migrations_are_idempotent(self, test_db):
        """Re-running is a no-op; it used to be _init_tables being re-callable."""
        from backend.db import run_migrations

        before = await _tables(test_db)
        assert await run_migrations(test_db) == []
        assert await _tables(test_db) == before


class TestErrorsTable:
    """errors table operations."""

    async def test_insert_and_select_error(self, test_db):
        await test_db.execute(
            "INSERT INTO errors (workflow_id, workflow_name, error_message) VALUES (?, ?, ?)",
            ("wf1", "Test WF", "Something broke"),
        )
        rows = await test_db.fetch("SELECT * FROM errors")
        assert len(rows) == 1
        assert rows[0]["workflow_id"] == "wf1"
        assert rows[0]["error_message"] == "Something broke"
        assert rows[0]["error_type"] == "Error"  # default

    async def test_error_ids_are_generated_in_sequence(self, test_db):
        for i in range(3):
            await test_db.execute(
                "INSERT INTO errors (workflow_id, workflow_name, error_message) VALUES (?, ?, ?)",
                (f"wf{i}", "WF", f"Error {i}"),
            )
        ids = [r["id"] for r in await test_db.fetch("SELECT id FROM errors ORDER BY id")]
        assert ids == [1, 2, 3], "the fixture should reset identities between tests"

    async def test_error_defaults(self, test_db):
        r = await test_db.execute(
            "INSERT INTO errors (workflow_id, error_message) VALUES (?, ?)",
            ("wf1", "err"),
        )
        rows = await test_db.fetch("SELECT * FROM errors WHERE id = ?", (r.lastrowid,))
        row = rows[0]
        assert row["workflow_name"] == "Unknown Workflow"
        assert row["execution_id"] == ""
        assert row["node_name"] == ""
        assert row["error_type"] == "Error"
        assert row["occurred_at"] is not None


class TestHealthChecksTable:
    """health_checks table operations."""

    async def test_insert_health_check(self, test_db):
        await test_db.execute(
            "INSERT INTO health_checks (endpoint_name, endpoint_url, status, response_ms) "
            "VALUES (?, ?, ?, ?)",
            ("n8n-main", "http://localhost:5678/healthz", "ok", 42),
        )
        rows = await test_db.fetch("SELECT * FROM health_checks")
        assert len(rows) == 1
        assert rows[0]["status"] == "ok"
        assert rows[0]["response_ms"] == 42
