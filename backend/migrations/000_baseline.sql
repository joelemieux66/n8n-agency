-- 000_baseline.sql
-- Base schema inherited from AgeniusDesk, ported to Postgres.
--
-- This replaces the SQLite DDL that used to live in backend/database.py's
-- _init_tables and _migrate. Keeping it here means upstream edits to that
-- function surface as a merge conflict we translate deliberately, rather than
-- diverging silently.
--
-- Timestamp columns stay TEXT rather than becoming TIMESTAMPTZ. The inherited
-- code reads, compares, slices, and JSON-serialises these values as strings in
-- dozens of places; asyncpg would hand back datetime objects and break all of
-- them. agd_now() reproduces SQLite's datetime('now') byte for byte, so this
-- migration changes the engine and nothing else. Moving to real timestamp
-- types is a separate, deliberate change.

CREATE OR REPLACE FUNCTION agd_now() RETURNS TEXT
    LANGUAGE SQL STABLE AS
$$ SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') $$;

-- Overload for SQLite's datetime('now', modifier). SQLite modifier strings
-- ('-7 days', '-24 hours') are already valid Postgres interval literals, so
-- the call sites keep their shape and stay parameterised.
CREATE OR REPLACE FUNCTION agd_now(modifier TEXT) RETURNS TEXT
    LANGUAGE SQL STABLE AS
$$ SELECT to_char((now() + modifier::interval) AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') $$;

CREATE TABLE IF NOT EXISTS errors (
            id BIGSERIAL PRIMARY KEY,
            instance_id TEXT NOT NULL DEFAULT '',
            workflow_id TEXT NOT NULL,
            workflow_name TEXT NOT NULL DEFAULT 'Unknown Workflow',
            execution_id TEXT DEFAULT '',
            node_name TEXT DEFAULT '',
            error_message TEXT NOT NULL,
            error_type TEXT DEFAULT 'Error',
            occurred_at TEXT NOT NULL DEFAULT agd_now()
        );

        CREATE TABLE IF NOT EXISTS health_checks (
            id BIGSERIAL PRIMARY KEY,
            endpoint_name TEXT NOT NULL,
            endpoint_url TEXT NOT NULL,
            status TEXT NOT NULL,
            response_ms INTEGER DEFAULT 0,
            checked_at TEXT NOT NULL DEFAULT agd_now()
        );

        CREATE TABLE IF NOT EXISTS messages (
            id BIGSERIAL PRIMARY KEY,
            title TEXT DEFAULT '',
            body TEXT DEFAULT '',
            level TEXT NOT NULL DEFAULT 'info',
            source TEXT DEFAULT '',
            occurred_at TEXT NOT NULL DEFAULT agd_now()
        );

        CREATE TABLE IF NOT EXISTS metric_snapshots (
            id BIGSERIAL PRIMARY KEY,
            source TEXT NOT NULL,
            metric_key TEXT NOT NULL,
            scope TEXT DEFAULT '',
            value_json TEXT NOT NULL,
            as_of TEXT NOT NULL DEFAULT agd_now(),
            ttl_seconds INTEGER NOT NULL DEFAULT 900,
            UNIQUE(source, metric_key, scope)
        );

        CREATE TABLE IF NOT EXISTS notification_routes (
            id BIGSERIAL PRIMARY KEY,
            event_class TEXT NOT NULL UNIQUE,
            slack_channel TEXT DEFAULT '',
            discord_channel TEXT DEFAULT '',
            severity TEXT DEFAULT 'info',
            enabled INTEGER DEFAULT 1,
            coalesce_seconds INTEGER DEFAULT 60,
            updated_at TEXT NOT NULL DEFAULT agd_now()
        );

        CREATE INDEX IF NOT EXISTS idx_errors_occurred ON errors(occurred_at DESC);
        CREATE INDEX IF NOT EXISTS idx_errors_workflow ON errors(workflow_id);
        -- idx_errors_instance lives in _migrate because upgraded installs add
        -- the instance_id column via ALTER; creating the index here would fail
        -- on first boot of an existing DB before the migration runs.
        CREATE INDEX IF NOT EXISTS idx_health_endpoint ON health_checks(endpoint_name, checked_at DESC);
        CREATE INDEX IF NOT EXISTS idx_messages_occurred ON messages(occurred_at DESC);
        CREATE INDEX IF NOT EXISTS idx_metric_source_as_of ON metric_snapshots(source, as_of DESC);

        -- Claude Code agent runs captured via PreToolUse/PostToolUse hooks.
        -- One row per Agent-tool invocation. session_id groups runs from the
        -- same Claude Code session; parent_run_id is populated when a running
        -- agent spawns a child (best-effort from session lineage).
        CREATE TABLE IF NOT EXISTS agent_runs (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            parent_run_id TEXT,
            subagent_type TEXT DEFAULT '',
            description TEXT DEFAULT '',
            prompt TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'running',
            result TEXT DEFAULT '',
            error TEXT DEFAULT '',
            token_usage TEXT DEFAULT '',
            started_at TEXT NOT NULL DEFAULT agd_now(),
            ended_at TEXT,
            duration_ms INTEGER
        );

        CREATE INDEX IF NOT EXISTS idx_agent_runs_session ON agent_runs(session_id, started_at DESC);
        CREATE INDEX IF NOT EXISTS idx_agent_runs_parent ON agent_runs(parent_run_id);
        CREATE INDEX IF NOT EXISTS idx_agent_runs_status ON agent_runs(status);
        CREATE INDEX IF NOT EXISTS idx_agent_runs_started ON agent_runs(started_at DESC);

        -- Registered external knowledge sources (Qdrant collections, remote
        -- search APIs, etc). `description` is the routing signal — MCP-using
        -- agents read it to pick which sources to query. `config_json` is a
        -- kind-specific JSON blob (qdrant: url/collection/vector_name/
        -- api_key_secret/embedder). Secrets referenced by name via the
        -- dashboard secrets store; nothing sensitive lives in this row.
        CREATE TABLE IF NOT EXISTS knowledge_sources (
            id BIGSERIAL PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            config_json TEXT NOT NULL DEFAULT '{}',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT agd_now(),
            updated_at TEXT NOT NULL DEFAULT agd_now()
        );

        -- YouTube research jobs (Research tab). One row per video studied.
        -- status: queued -> downloading -> transcribing -> analyzing -> done
        --         (deepdiving when the deep-dive panel is kicked off)
        --         error on any failure. engine is the requested transcription
        -- engine (whisper/captions); engine_used records what actually served
        -- it after fallback. Big text blobs (transcript_text, breakdown_md,
        -- deepdive_md) live here so the UI never reads the filesystem; the same
        -- artifacts are mirrored to the research-vault git folder by pipeline.
        CREATE TABLE IF NOT EXISTS research_jobs (
            id TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            video_id TEXT DEFAULT '',
            title TEXT DEFAULT '',
            channel TEXT DEFAULT '',
            duration_seconds INTEGER,
            engine TEXT NOT NULL DEFAULT 'whisper',
            engine_used TEXT DEFAULT '',
            depth TEXT NOT NULL DEFAULT 'single',
            model TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            progress TEXT DEFAULT '',
            error TEXT DEFAULT '',
            transcript_text TEXT DEFAULT '',
            transcript_json TEXT DEFAULT '',
            breakdown_md TEXT DEFAULT '',
            deepdive_md TEXT DEFAULT '',
            artifact_dir TEXT DEFAULT '',
            destination TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT agd_now(),
            updated_at TEXT NOT NULL DEFAULT agd_now()
        );

        CREATE INDEX IF NOT EXISTS idx_research_jobs_created ON research_jobs(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_research_jobs_status ON research_jobs(status);

        -- LangGraph ops-triage runs (LangGraph tab). One row per triage run.
        -- id is a full UUID4 (doubles as the LangSmith run id). `events` is the
        -- JSON log of every `langgraph:run` WebSocket event, appended as the run
        -- streams, so past runs replay the exact tool-call timeline.
        CREATE TABLE IF NOT EXISTS langgraph_runs (
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL DEFAULT 'ops-triage',
            target TEXT NOT NULL DEFAULT 'latest',
            prompt TEXT DEFAULT '',
            model TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'running',
            triage_md TEXT DEFAULT '',
            trace_url TEXT DEFAULT '',
            total_tokens INTEGER NOT NULL DEFAULT 0,
            total_cost DOUBLE PRECISION NOT NULL DEFAULT 0,
            usage_detail TEXT NOT NULL DEFAULT '{}',
            error TEXT DEFAULT '',
            events TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL DEFAULT agd_now(),
            updated_at TEXT NOT NULL DEFAULT agd_now()
        );

        CREATE INDEX IF NOT EXISTS idx_langgraph_runs_created ON langgraph_runs(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_langgraph_runs_agent ON langgraph_runs(agent_id, created_at DESC);

-- Formerly backend/database.py::_migrate. Postgres has ADD COLUMN IF NOT
-- EXISTS, so the PRAGMA-guarded Python branches are unnecessary.
ALTER TABLE errors          ADD COLUMN IF NOT EXISTS instance_id  TEXT NOT NULL DEFAULT '';
ALTER TABLE research_jobs   ADD COLUMN IF NOT EXISTS destination  TEXT NOT NULL DEFAULT '';
ALTER TABLE research_jobs   ADD COLUMN IF NOT EXISTS model        TEXT NOT NULL DEFAULT '';
ALTER TABLE langgraph_runs  ADD COLUMN IF NOT EXISTS agent_id     TEXT NOT NULL DEFAULT 'ops-triage';
ALTER TABLE langgraph_runs  ADD COLUMN IF NOT EXISTS total_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE langgraph_runs  ADD COLUMN IF NOT EXISTS total_cost   DOUBLE PRECISION NOT NULL DEFAULT 0;
ALTER TABLE langgraph_runs  ADD COLUMN IF NOT EXISTS usage_detail TEXT NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS idx_errors_instance ON errors(instance_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_langgraph_runs_agent ON langgraph_runs(agent_id, created_at DESC);

-- Voice capture was removed 2026-06-10; drop the orphan table on upgrades.
DROP TABLE IF EXISTS voice_items;

-- The SQLite _migrate backfilled errors.instance_id from the active instance.
-- Omitted here: a fresh Postgres database has no pre-existing rows to orphan.
