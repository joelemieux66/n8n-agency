Last updated: 2026-11-24

# Data model

n8n Agency keeps its state in PostgreSQL. Since 2026-11-24 (migration 026) that includes instances, configuration and the encrypted secret store, which were JSON files under `data/` before. A few files stay under `data/`; they are listed below. PostgreSQL is required; there is no SQLite in the dashboard process.

## PostgreSQL

| Item | Value |
|---|---|
| Connection | `DATABASE_URL`, else assembled from parts (`backend/db.py`). asyncpg pool |
| Migrations | Numbered SQL files in `backend/migrations/`, `000` to `032`, applied in ascending order at startup by `backend.db.run_migrations()`. Each file runs in one transaction |
| Ledger | `schema_migrations (version, name, applied_at)`, created by the runner |
| Idempotency | Forward files use `CREATE TABLE IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`, `ON CONFLICT DO NOTHING` |
| Rollbacks | Every forward file has an `NNN_rollback.sql`. The runner never runs them; they are for manual use |
| Timestamps | Two conventions. TEXT `YYYY-MM-DD HH24:MI:SS` UTC from `agd_now()` (function defined in 000). BIGINT UTC epoch seconds in the tables from 010 on, where noted. `otel_spans.*_ns` are unix nanoseconds |
| Rules | `backend/migrations/README.md` |

### Migrations

| File | Effect |
|---|---|
| `000_baseline.sql` | `agd_now()`, `errors`, `health_checks`, `messages`, `metric_snapshots`, `notification_routes`, `agent_runs`, `knowledge_sources`, `research_jobs`, `langgraph_runs`. Drops `voice_items` if present |
| `001_foundation.sql` | Scaffold: `tenants`, `instances`, `execution_costs`, `error_patterns`, `bcrd_backups`, `bcrd_schedules`, `bcrd_deployments`, `model_routing_profiles`, `users`, `secrets`, `sessions`, `api_keys`, `audit_log`, `integrations`. Seeds a `default` tenant |
| `002_alter_errors.sql` | `errors` gains `tenant_id`, `instance_id`, `platform`, `diagnosis_json`, `pattern_id`, `remediation` |
| `003_notes.sql` | `notes_fts`, `notes_meta`, `note_links` |
| `004_promotion_runs.sql` | `promotion_runs`, `promotion_run_items` |
| `005_langgraph_report.sql` | `langgraph_runs.report` |
| `006_module_installs.sql` | `module_installs` |
| `007_workspace_scope.sql` | `langgraph_runs.workspace_id` |
| `008_n8n_events.sql` | `n8n_events` |
| `009_otel.sql` | `otel_spans`, `otel_instance_map` |
| `010_llm_cost.sql` | Nine `llm_cost_*` tables. Seeds the `llm_cost.alert` row in `notification_routes` |
| `011_ticket_sink.sql` | `ticket_sink_state` |
| `012_reliability_consumption.sql` | Five `reliability_*` tables, three `consumption_*` tables |
| `013_alerts.sql` | `alerts`, `workflow_owners`, `alert_destinations`, `alert_subscriptions`, `alert_automation_settings`, `alert_notifications` |
| `014_model_lifecycle.sql` | `llm_model_refs`, `llm_model_lifecycle`, `llm_lifecycle_overrides` |
| `015_auth.sql` | Drops the 001 `users`, `sessions`, `api_keys` (see below) and creates the account model: `users`, `user_emails`, `identities`, `orgs`, `memberships`, `org_domains`, `idps`, `invites`, `sessions`, `auth_tokens`, `saml_assertion_ids`, `recovery_codes`, `api_keys`, `login_attempts`. Seeds org `default` |
| `016_sso.sql` | `sso_pending`; `idps.last_test_json` |
| `017_saml.sql` | `sessions.idp_name_id`, `sessions.idp_session_index` |
| `018_cloud.sql` | `users.last_org_id`, `orgs.personal_user_id`, `orgs.trial_ends_at` |
| `019_tenancy.sql` | `workspaces` (seeds row `default`), `ingest_tokens`; `org_id TEXT NOT NULL DEFAULT 'default'` on `errors`, `messages`, `n8n_events`, `otel_spans` |
| `020_queue_samples.sql` | `queue_samples`, `worker_samples` |
| `021_otel_agent_span_cost.sql` | Data fix, no DDL. Clears the cost fields on n8n agent spans in `otel_spans` (`cost_source = 'otel_genai'`, operation `invoke_agent`), which repeated the total of their model calls |
| `022_worker_samples_pod_facts.sql` | `worker_samples.restarts`, `worker_samples.started_at` |
| `023_retire_billing_role.sql` | No schema change. `billing` memberships become `member` with no workspace roles, open `billing` invites are revoked, IdP group rules that map to `billing` become `member` with no workspace roles |
| `024_revoke_unverified_auth.sql` | Data fix, no DDL. Revokes open SAML and OIDC sessions (`revoked_reason = sso_policy_upgrade`), marks unused verify, email change and reset tokens used, and revokes open invites, so each is issued again under the domain-bound rules |
| `025_clean_stored_colors.sql` | Data fix, no DDL. Clears a stored `workspaces.color` or `instances.color` that is not a plain CSS colour (the pattern in `backend/colors.py`) |
| `026_state_stores.sql` | `state_versions` and the state store tables: `n8n_instances`, `app_settings`, `assistant_settings`, `feature_flags`, `mcp_servers`, `secret_store`, `secret_scopes`, `docker_hosts`, `k8s_clusters`, `module_endpoints`, `credential_mirrors`. Creates them empty; the rows come from the JSON files at boot (`backend/state_store.py`) |
| `027_templates_and_rollouts.sql` | `instance_groups`, `instance_group_members`, `workflow_templates`, `workflow_template_versions`, `template_links`, `template_rollouts`, `template_rollout_targets` |
| `028_template_parameters.sql` | `workflow_templates.parameters`, `template_links.params` |
| `029_rollout_exclusion.sql` | `template_rollouts.heartbeat_at`; halts all but the newest `running` rollout per template (their unfinished targets fail); partial unique index `uq_template_rollouts_one_active` allows one `running` or `rolling_back` rollout per template |
| `030_template_bundles.sql` | `workflow_template_versions.members` and `.tables`, `workflow_templates.bundle`, `template_links.bundle_state` (template bundles); `promotion_run_items.seq` (write order, for newest-first rollback of bundle runs; NULL on rows written before 030) |
| `031_template_projects.sql` | `template_links.project_id` / `.project_name` (one copy per template, instance and project), `template_rollout_targets.project_id` / `.project_name`, `instance_group_members.project_id` / `.project_name` (key now `(group_id, instance_id, project_id)`), `workflow_templates.source_project_id` |
| `032_org_foreign_keys.sql` | Foreign keys from `org_id` to `orgs(id)` on `workspaces`, `ingest_tokens`, `instance_groups`, `workflow_templates` and `template_rollouts`, added `NOT VALID`: new and changed rows are checked, rows already there are not |

The 015 drop is guarded per table. A table is treated as the 001 shape when it has a column the new table lacks (`users.username`, `sessions.refresh_token_hash`, `api_keys.user_id`). A legacy table holding rows aborts the migration with the row count.

### Accounts and orgs

Read and written by `backend/auth/`. All created by 015 unless noted.

| Table | Last altered | Purpose |
|---|---|---|
| `users` | 018 | One person: `display_name`, `status` (`active`, `disabled`, `pending_verification`), `mfa_enabled`, `mfa_secret_enc`, `last_login_at`, `last_org_id` (the org a login lands on) |
| `user_emails` | 015 | Normalized addresses, primary key `email`. `kind` is `primary` or `alias`; `verified_at` |
| `identities` | 015 | One way a user authenticates: `provider` (`password`, `google`, `microsoft`, `github`, or an IdP id), `subject` (the user id for `password`), `password_hash`. Unique on `(provider, subject)` |
| `orgs` | 018 | Tenant and billing boundary: `slug`, `name`, `plan`, `sso_mode` (`off`, `optional`, `required`), `sso_breakglass_owners`, `mfa_required`, `session_idle_sec`, `session_max_sec`, `default_workspace_roles_json`, `billing_customer_id`, `personal_user_id`, `trial_ends_at`, `deleted_at`. `plan`, `trial_ends_at` and `billing_customer_id` are left from the removed plans and no longer read |
| `memberships` | 015 | `(org_id, user_id)`: `org_role` (`owner`, `admin`, `member`), `workspace_roles_json` (workspace id or `*` mapped to `viewer`, `operator` or `admin`), `managed_by` (`admin`, `idp`), `ended_at` |
| `org_domains` | 015 | Email domains an org claims: `verify_token` (DNS TXT at `_agd-verify.<domain>`), `verified_at`, `auto_join` |
| `idps` | 016 | An org's OIDC or SAML provider: `kind`, `enabled`, `config_json` (secrets as `$refs`), `attribute_map_json`, `group_role_map_json`, `jit_provisioning`, `allow_idp_initiated`, `rp_logout`, `last_test_ok_at`, `last_test_json` |
| `sso_pending` | 016 (created) | Users an IdP asserted who have no membership: `(org_id, email)`, `idp_id`, `subject`, `groups_json`, `attempts` |
| `invites` | 015 | `email`, `org_role`, `workspace_roles_json`, `token_hash`, `invited_by`, `expires_at`, `accepted_at`, `revoked_at` |
| `sessions` | 017 | Server-side session; `id` is the SHA-256 of the cookie value. `active_org_id`, `auth_method`, `idp_id`, `assurance` (`password`, `mfa`, `sso`), `fresh_until`, `ip`, `user_agent`, `expires_at`, `revoked_at`, `revoked_reason`, `idp_name_id`, `idp_session_index` |
| `auth_tokens` | 015 | Single-use tokens by `kind` (email verify, password reset, email change, pre-login state, MFA challenge): `payload_json`, `token_hash`, `expires_at`, `used_at` |
| `saml_assertion_ids` | 015 | SAML replay store: assertion `id`, `idp_id`, `seen_at` |
| `recovery_codes` | 015 | MFA recovery codes: `(user_id, code_hash)`, `used_at` |
| `api_keys` | 015 | Public API keys per org: `owner_user_id`, `name`, `key_prefix`, `key_hash` (SHA-256, unique), `scopes_json`, `workspace_id`, `expires_at`, `last_used_at`, `disabled_at` |
| `login_attempts` | 015 | `email`, `ip`, `at`, `ok`. Feeds lockout (`backend/auth/limits.py`) |
| `ingest_tokens` | 019 (created) | Per-org machine-ingest tokens: `kind` (`webhook`, `otel`), `name`, `token_prefix`, `token_hash` (unique), `created_by`, `last_used_at`, `disabled_at` |
| `workspaces` | 019 (created) | Workspace records per org: `org_id`, `name`, `color`, `projects_json` (instance id to linked n8n team project), `seq` (creation order), `archived_at`. Written by `backend/workspace_records.py`, which also refreshes a process-wide copy in `backend/config.py`. An id is never reissued |

Boot bootstrap (`backend/auth/bootstrap.py`), every start, idempotent: org `default` exists; `data/users.json` entries become `users`, `user_emails`, a password identity and a membership on `default`; `data/api_keys.json` entries become `api_keys` rows under `default`; `AGD_EDGE_ADMINS` identities become users with an owner membership; `config.json` workspace entries are imported once (flag `workspaces_imported`); every live org gets a workspace.

### Operations

| Table | Created | Last altered | Written by | Purpose |
|---|---|---|---|---|
| `errors` | 000 | 019 | `errors`, `n8n_events` | One row per n8n failure: `instance_id`, `workflow_id`, `workflow_name`, `execution_id`, `node_name`, `error_message`, `error_type`, `occurred_at`, `org_id`. The 002 columns (`tenant_id`, `platform`, `diagnosis_json`, `pattern_id`, `remediation`) exist |
| `messages` | 000 | 019 | `messages` | `title`, `body`, `level`, `source`, `occurred_at`, `org_id` |
| `n8n_events` | 008 | 019 | `n8n_events` | n8n log-streaming events: `instance_id`, `event_id`, `event_name`, `ts`, `received_at`, `workflow_id`, `execution_id`, `actor`, `payload_json`, `org_id`. Also read by `reliability/rollup.py` |
| `ticket_sink_state` | 011 | 011 | `ticket_sink` | One row per error group filed as a PSA ticket: `group_key` (instance, workflow, node and error type joined by a pipe), `psa_ticket_id`, `ticket_number`, `occurrences`, `last_replied_at`, `closed_ticket_ids` (JSON list) |
| `notification_routes` | 000 | 000 | `notifications` | Event class to Slack and Discord channel, `severity`, `enabled`, `coalesce_seconds` |
| `metric_snapshots` | 000 | 000 | none | Unused since 2026-11-24, when the Analytics module was removed. The table and its rows are left in place |
| `promotion_runs` | 004 | 004 | `n8n_promote` | One row per non-dry promotion: source and target instance, `status` (`completed`, `rolled_back`, `partially_rolled_back`), `replace_mode`, `rolled_back_at` |
| `promotion_run_items` | 004 | 030 | `n8n_promote` | One row per workflow touched: `action` (`created`, `replaced`), `snapshot`, `before_active`, `after_active`, `rolled_back_at`, `rollback_error`, `seq` (write order, 030; NULL on earlier rows). Cascades from `promotion_runs` |
| `instance_groups` | 027 | 027 | `n8n_templates` | Named instance sets per org: `name` (unique per org), `description`, `color` |
| `instance_group_members` | 027 | 031 | `n8n_templates` | `(group_id, instance_id, project_id)`, plus `project_name`; `project_id` '' is the whole instance. Cascades from `instance_groups` |
| `workflow_templates` | 027 | 031 | `n8n_templates` | One row per template: `org_id`, `name`, `source_instance_id`, `source_workflow_id`, `latest_version`, `parameters` (JSON list of customer parameters, 028), `bundle` (JSON `{include_subworkflows, data_tables, error_workflow}`, 030), `source_project_id` (the n8n project of the source workflow, recorded at publish, 031) |
| `workflow_template_versions` | 027 | 030 | `n8n_templates` | `(template_id, version)`: `definition` (JSON), `fingerprint`, `note`, `members` (JSON: the workflows the root calls and its error workflow, each `{key, role, name, definition, fingerprint}`, 030), `tables` (JSON: Data Table schemas `{key, name, columns}`, 030). Cascades from `workflow_templates` |
| `template_links` | 027 | 031 | `n8n_templates` | One deployed copy per `(template_id, instance_id, project_id)` (`project_id` '' when no project was chosen; `project_name` for display, 031): `workflow_id`, `version`, `cred_map`, `deployed_fingerprint`, `baseline` (the copy as deployed, n8n's own normalisation replayed), `params` (customer values, 028), `bundle_state` (JSON: per member key the copy's `workflow_id`, `baseline`, `template_fp`; source to target Data Table ids, 030), `pinned`, `status`, `change_count`, `status_detail`, `checked_at` |
| `template_rollouts` | 027 | 029 | `n8n_templates` | One per rollout: `template_id`, `version`, `status` (`running`, `rolling_back`, `completed`, `halted`, `rolled_back`, `partially_rolled_back`), `options`, `heartbeat_at` (stamped while the rollout or its rollback runs; a stopped heartbeat marks it `halted`, 029). At most one `running` or `rolling_back` per template (029) |
| `template_rollout_targets` | 027 | 031 | `n8n_templates` | One per target (instance, plus `project_id` / `project_name`, 031): `status`, `action` (`created`, `updated`, `merged`, `none`), `promotion_run_id`, `workflow_id`, `activated`, `unmapped`, `message`, `prev_link` (restored on rollback) |
| `module_installs` | 006 | 006 | `modules` | One row per confirmed community module install: `module_id`, `repo`, `ref`, `resolved_sha`, `capabilities_json`, `scan_summary`, `scan_max_severity`, `approved_by`, `approved_at` |

### Observe and LLM Cost

| Table | Created | Last altered | Written by | Purpose |
|---|---|---|---|---|
| `otel_spans` | 009 | 019 (021 data fix) | `observability` | OTLP spans received or rebuilt from execution history (`origin = 'backfill'`): trace, span and parent ids, `instance_id`, `workflow_id`, `execution_id`, `start_ns`, `end_ns`, `status`, `attributes_json`; cost fields (`model`, `tokens_in`, `tokens_out`, `cost_usd`, `cost_source`, prices, `cost_is_estimate`, `priced_at`); health fields (`health_status`, `error_type`, `error_summary`, `http_status`, `silent`, `checked_at`); `org_id`. Unique on `(trace_id, span_id)`. Read by `llm_cost` for attributed spend and model lifecycle |
| `otel_instance_map` | 009 | 009 | `observability` | Exporter identity (`resource_hash`) pinned to an instance: `instance_id`, `source`, `learned_at` |
| `llm_cost_sources` | 010 | 010 | `llm_cost` | Billing sources: `type`, `display_name`, `enabled`, `interval_sec`, `options_json`. The `instance_id` option inside `options_json` links a source to the n8n instance it pays for; there is no column for it |
| `llm_cost_snapshots` | 010 | 010 | `llm_cost` | Latest snapshot per source plus the last healthy one: `current_json`, `last_good_json`, `failures`, `last_duration_ms` |
| `llm_cost_push` | 010 | 010 | `llm_cost` | One pushed snapshot per `(device_id, source_id)` |
| `llm_cost_devices` | 010 | 010 | `llm_cost` | Push devices: `name`, `source_id`, `token_hash` (unique), `token_prefix`, `last_seen_at`, `last_host`, `revoked_at` |
| `llm_cost_quota_samples` | 010 | 010 | `llm_cost` | Quota history per `(source_id, scope, label, bucket_ts)`: `pct`, `used`, `lim`, `unit`, `resets_at` |
| `llm_cost_spend_samples` | 010 | 010 | `llm_cost` | Spend history per `(source_id, spend_window, bucket_ts)`: `amount`, `currency`, `estimated` |
| `llm_cost_events` | 010 | 010 | `llm_cost` | Health transitions: `source_id`, `at`, `health`, `detail` |
| `llm_cost_alert_state` | 010 | 010 | `llm_cost` | Raised alerts, so notifications fire on transitions across restarts: `alert_key`, `level`, `title`, `since` |
| `llm_cost_settings` | 010 | 010 | `llm_cost` | Module settings and small flags as JSON documents: `key`, `value_json` |
| `llm_model_refs` | 014 | 014 | `llm_cost/lifecycle` | Model references per `(instance_id, workflow_id, platform, model_key)`: node names and types, `static_seen`, `runtime_seen`, `workflow_active`, `last_called_at`, window call, token and cost totals |
| `llm_model_lifecycle` | 014 | 014 | `llm_cost/lifecycle` | Merged deprecation catalog, one row per platform and model: `status`, `deprecated_on`, `retires_on`, `replacements_json`, `sources_json` |
| `llm_lifecycle_overrides` | 014 | 014 | `llm_cost/lifecycle` | Operator overrides keyed by `model_key`: `status`, dates, `replacements_json`, `ignore`, `alias_of`, `note`, `updated_by` |

Model price overrides, including the `local` flag, are not in PostgreSQL. They live in the price book file (`data/price_book.json`).

### Reliability, consumption, alerts, queues

| Table | Created | Last altered | Written by | Purpose |
|---|---|---|---|---|
| `reliability_daily_rollup` | 012 | 012 | `reliability` | Per `(instance_id, workflow_id, utc_day)`: `runs`, `successes`, `failures`, and the `sub_*` counts |
| `reliability_daily_coverage` | 012 | 012 | `reliability` | Days the dashboard was listening to an instance: `events_received`, `counted_runs`, `source`. A missing rollup row reads as zero only inside coverage |
| `reliability_findings` | 012 | 012 | `reliability` | One finding per `(instance_id, workflow_id, kind)`: `severity`, `score`, `magnitude`, `first_seen_at`, `last_seen_at`, `detector_version`, window, `evidence_json` |
| `reliability_dismissals` | 012 | 012 | `reliability` | Dismissal per `(instance_id, workflow_id, kind)`: `reason`, `expires_at`, `dismissed_severity`, `dismissed_by` |
| `reliability_scans` | 012 | 012 | `reliability` | Scan runs: `started_at`, `finished_at`, `status`, `trigger`, `summary_json`, `error_message` |
| `consumption_allowances` | 012 | 012 | `insights` | Allowance per `(scope_type, scope_id)`: `allowance_executions`, `period_start`, `period_days`, baseline, `updated_by` |
| `consumption_snapshots` | 012 | 012 | `insights` | Latest reading per instance: `reporting_status`, `successful`, `total`, `failed`, window, `synced_at`, `good_at` |
| `consumption_buckets` | 012 | 012 | `insights` | Per `(instance_id, bucket_start)`: `successful`, `total`, `failed` |
| `alerts` | 013 | 013 | `alerts` | Alerts with a lifecycle: `kind`, `severity`, `state`, `instance_id`, `workflow_id`, `dedup_key`, `finding_id`, `opened_at`, `last_seen_at`, `failure_count`, acknowledge and snooze fields, `closed_at`, `close_reason`, `evidence_json` |
| `workflow_owners` | 013 | 013 | `alerts` | Owners per workflow: `role`, `name`, `email`, `slack_user_id`, `confirmed_by` |
| `alert_destinations` | 013 | 013 | `alerts` | Destinations: `type`, `name`, `enabled`, `config_encrypted`, `host`, `last_delivery_state` |
| `alert_subscriptions` | 013 | 013 | `alerts` | Watches: `destination_id`, `scope_type` (`workflow`, `instance`, `workspace`, `fleet`), `scope_id`, `scope_filter`, `kinds`, `min_severity`, `recoveries`, `frequency`. The catch-all is `scope_type = 'fleet'` with `scope_filter = 'unowned'`. Cascades from `alert_destinations` |
| `alert_automation_settings` | 013 | 013 | `alerts` | Per `(instance_id, workflow_id)`: `failure_alerts` |
| `alert_notifications` | 013 | 013 | `alerts` | Outbox, one row per transition per recipient: `alert_id`, `transition`, `route`, `recipient_kind`, `recipient_key`, `channel`, `payload_json`, `state`, `attempts`, `not_before`, `last_error`, `idempotency_key` (unique). Cascades from `alerts` |
| `queue_samples` | 020 | 020 | `queues` | Raw samples per `(instance_id, ts, source)`: `waiting`, `active`, `delayed`, `failed`, `completed`, `redis_json`, `ok`, `error`. A NULL count means not read on that path, never zero |
| `worker_samples` | 020 | 022 | `queues` | Per `(instance_id, ts, member)`: `role`, `healthy`, `ready`, `latency_ms`, `error`, `restarts`, `started_at`. The last two are filled where the runtime reports them (Kubernetes pods) |

### State stores

Written through `backend/state_store.py` only. Every table has the same columns: `key TEXT PRIMARY KEY`, `value_json TEXT` (the record as JSON text), `pos BIGINT` identity (insert order, which is list order) and `updated_at`. One row per record, so a change to one record is one row write. Spec: `docs/specs/2026-11-24-state-stores-to-postgres.md`.

| Table | Created | Written by | Key | Value |
|---|---|---|---|---|
| `n8n_instances` | 026 | `backend/config.py` | instance id | The instance record: `id`, `name`, `url`, `api_key` (a `$N8N_KEY_<name>` reference, or encrypted), `color`, `owner_email`, `owner_password` (encrypted), `login_url`, `runtime`, `topology`, `deploy_ref`, `capabilities`, `agd_key_id`, `agd_key_label`, `workspace_id`, `event_source`, `events_token` (encrypted), `events_destination_id`, `events_callback_url`, `events_groups`, `queue`. Also a generated column `workspace_id` (missing reads as `default`), indexed |
| `secret_store` | 026 | `backend/config.py`, `admin` | secret name | A single value, or a compound entry `{type, fields}`. Values Fernet-encrypted. Referenced as `$NAME` |
| `secret_scopes` | 026 | `backend/config.py`, `admin` | secret name | Instance ids the secret may be mirrored to. Checked by the credential mirror for local secrets |
| `mcp_servers` | 026 | `assistant` (`mcp_client.py`) | server id | The server record. A pasted token is encrypted |
| `feature_flags` | 026 | `backend/features.py` | `profile`, `overrides.<feature id>` | The profile id; `true` or `false` per override |
| `assistant_settings` | 026 | `assistant` | setting name | Provider, model, jobs and the other assistant settings. Provider keys are `$refs` or encrypted |
| `app_settings` | 026 | `backend/config.py` | setting name | Every other top-level key the config document had: `active_instance`, `setup_complete`, `theme`, `module_isolation`, `backups`, `health_endpoints`, `langgraph`, `telemetry_enabled`, `_migrations`, `workspaces_imported`. `license_key` and `feature_overrides` may be left from the removed licence module; neither is read, apart from the one-time carry-over of `feature_overrides` (`docs/features-and-profiles.md`). Legacy `workspaces` entries stay after their one-time import and are not the record |
| `docker_hosts` | 026 | `docker_mgr` | host id | Registered Docker host. `$refs` only |
| `k8s_clusters` | 026 | `k8s_mgr` | cluster id | Registered Kubernetes cluster. `$refs` only |
| `module_endpoints` | 026 | `modules`, `_runtime` | `<module id>/<endpoint id>` | A pinned HTTP endpoint of a community module |
| `credential_mirrors` | 026 | `n8n_credentials` | `<instance id>/<secret>` | Secret to n8n credential mapping (`credential_id`, `credential_name`, `credential_type`, `mirrored_at`, `source`; `env` and `path` for Infisical). Infisical entries use `infisical:<name>` as the secret part. No secret values |
| `state_versions` | 026 | `backend/state_store.py` | store name | `version`, raised by one in the transaction of every write to that store. A replica reloads a store when the number it holds differs |

There is no `org_id` column on these tables. An instance belongs to a workspace and the workspace to an org (`workspaces.org_id`), as before; `n8n_instances.workspace_id` makes that a join. Secrets, MCP servers, feature switches and settings are per install, as they were in the files.

### Agents, knowledge, notes

| Table | Created | Last altered | Written by | Purpose |
|---|---|---|---|---|
| `agent_runs` | 000 | 000 | `agents` | Claude Code agent invocations captured by hooks: `session_id`, `parent_run_id`, `subagent_type`, `status`, `token_usage`, timings. Read by `llm_cost` |
| `langgraph_runs` | 000 | 007 | `langgraph_agent` | Fleet agent runs: `agent_id`, `target`, `prompt`, `model`, `status`, `triage_md`, `trace_url`, `total_tokens`, `total_cost`, `usage_detail`, `events`, `report` (005), `workspace_id` (007). Read by `llm_cost` |
| `knowledge_sources` | 000 | 000 | `knowledge` | Registered sources: `name`, `kind`, `description`, `config_json`, `enabled` |
| `notes_fts` | 003 | 003 | `notes` | Full-text index over the vault: `path`, `title`, `body`, `tags`, generated `tsv` |
| `notes_meta` | 003 | 003 | `notes` | Per note: `title`, `mtime`, `size`, `tags`, `links` |
| `note_links` | 003 | 003 | `notes` | Link graph: `(src, dst)` |

The notes tables are derived from the markdown vault on disk and can be rebuilt.

### Tables no application code reads or writes

These exist after migration 026. No query against them was found in `backend/` or `modules/`. Do not build on them and do not assume they hold data.

| Table | Created | Note |
|---|---|---|
| `tenants` | 001 | Holds the seeded `default` row |
| `instances` | 001 | Live instances are in `n8n_instances` (026) |
| `execution_costs` | 001 | |
| `error_patterns` | 001 | |
| `bcrd_backups`, `bcrd_schedules`, `bcrd_deployments` | 001 | Backups are files under `data/backups/` |
| `model_routing_profiles` | 001 | |
| `secrets` | 001 | Live secrets are in `secret_store` (026) |
| `audit_log` | 001 | The audit trail is the `agd.audit` logger (`backend/audit.py`) |
| `integrations` | 001 | |
| `health_checks` | 000 | |
| `research_jobs` | 000 | The built-in research module is retired. The bundled `youtube-research` module imports these rows once into its own store |

The unused `data_migrate_legacy.py`, which targeted the 001 `instances`, `secrets` and `users` tables, was removed on 2026-12-11.

### Dropped

| Table | Dropped by |
|---|---|
| `users`, `sessions`, `api_keys` in the 001 shape | 015 (replaced by the account model under the same names) |
| `voice_items` | 000 |

## Files under `data/`

Owned by the dashboard process. `data/.secret_key` holds the Fernet key for every encrypted value unless `SECRET_KEY` is set in the environment; without the key those values are unrecoverable.

`config.json`, `secrets.json`, `secret_scope.json`, `credential_mirrors.json`, `clusters.json`, `docker_hosts.json` and `module-endpoints.json` are no longer state. Each is imported into its tables on the first boot of a build with migration 026 and renamed to `<name>.imported-<UTC date>` (`docs/upgrading.md`, `docs/backup-restore.md`). A process without a database (a unit test, a script) still reads and writes them.

| File | Owner | Contents |
|---|---|---|
| `users.json` | `admin` | Written by `/api/admin/users`: `username`, `display_name`, `role`, `password_hash`, `salt`. Import source for the accounts tables at boot; sign-in reads the tables |
| `api_keys.json` | legacy | Import source only. Keys are created in and verified against the `api_keys` table |
| `price_book.json` | `backend/pricing.py` | LLM price book cache and operator overrides (`overrides`, each with an optional `local` flag) |
| `<name>.json.imported-<date>` | `backend/state_store.py` | The seven imported files as they were on the day of the import. Not read |
| `modules-lock.json` | `modules` | Community module install lock. It describes the module tree on this volume, so it stays next to it |
| `template_state/<template>/<instance>.json` | `docker_mgr` | Deploy form state per bundle, mode 600. Not moved: a bundle deployed before secrets were minted into the store can hold key material here |
| `vault-default-services.json`, `vault-credential-opt-in.json` | `docker_mgr` post-deploy hook | Service registry and the credential opt-in list pushed to the Agent Vault on bootstrap |
| `.vault_admin_creds`, `.vault_admin_token`, `vault-ca.pem` | `vault` | Vault sidecar credentials and CA |
| `knowledge_instructions.md` | `knowledge` | Routing-guide markdown |
| `workspace/` | `notes` | The markdown vault |
| `backups/` | `backups` | Workflow backup files per instance |
| `themes/` | none | Not read. Held custom themes until the theme set was cut to four built-ins; the image still creates the directory and files left in it are ignored |

## Where each thing lives

| State | Store |
|---|---|
| Instances, capability records, queue overrides, feature switches, settings, MCP servers, Docker hosts, clusters | PostgreSQL, state store tables (026) |
| Secrets and their scopes | PostgreSQL `secret_store` (values encrypted), `secret_scopes` |
| Bundle template state, module tree and lock, price book, SSH known hosts | Files under `data/` |
| Accounts, orgs, memberships, sessions, IdPs, API keys, ingest tokens, workspaces | PostgreSQL |
| Errors, events, messages, traces, LLM cost, reliability, consumption, alerts, queue samples, runs, notes index, promotions, module installs | PostgreSQL |
| n8n workflows, credentials, executions | n8n's own database |

Backups need both the `data/` volume and the PostgreSQL volume; see `backup-restore.md`.
