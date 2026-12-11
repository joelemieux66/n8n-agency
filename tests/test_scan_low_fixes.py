"""Low findings from the full-repo scan of 2026-12-11.

- With AGD_EDGE_SECRET set, an edge identity header counts only alongside the proxy's secret.
- Fleet health follows n8n's cursor and counts crashed runs as failures.
- The HA summary's agent-run counts read UTC folders and the timestamps in progress.json.
- Span attributes never carry a NUL into a column read back as jsonb, and migration 021 skips rows that do.
- org_id on the 019 and 027 tables references orgs(id).
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import pytest
import respx
from httpx import Response
from starlette.requests import Request

from backend import auth_gate
from backend.config import settings

N8N = "http://n8n.test:5678"


# ── Edge secret ──────────────────────────────────────────────────────────────


def _request(headers: dict) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": "GET", "path": "/", "headers": raw, "query_string": b""})


def test_without_a_secret_the_edge_header_counts(monkeypatch):
    monkeypatch.setattr(settings, "agd_edge_secret", "")
    assert auth_gate.edge_identity(_request({"X-Forwarded-User": "ops@example.com"})) == "ops@example.com"


def test_with_a_secret_the_header_alone_does_not_count(monkeypatch):
    monkeypatch.setattr(settings, "agd_edge_secret", "s3cret")
    assert auth_gate.edge_identity(_request({"X-Forwarded-User": "ops@example.com"})) == ""
    wrong = {"X-Forwarded-User": "ops@example.com", "X-AGD-Edge-Secret": "guess"}
    assert auth_gate.edge_identity(_request(wrong)) == ""


def test_with_a_secret_the_proxys_request_counts(monkeypatch):
    monkeypatch.setattr(settings, "agd_edge_secret", "s3cret")
    ok = {"Cf-Access-Authenticated-User-Email": "ops@example.com", "X-AGD-Edge-Secret": "s3cret"}
    assert auth_gate.edge_identity(_request(ok)) == "ops@example.com"


def test_the_enterprise_caddyfile_sends_the_secret():
    caddy = (Path(__file__).parent.parent / "deploy/enterprise-stack/caddy/Caddyfile").read_text()
    assert "request_header X-AGD-Edge-Secret {env.AGD_EDGE_SECRET}" in caddy
    compose = (Path(__file__).parent.parent / "deploy/enterprise-stack/compose.yaml").read_text()
    assert compose.count("AGD_EDGE_SECRET: ${AGD_EDGE_SECRET:-}") == 2


# ── Fleet health ─────────────────────────────────────────────────────────────


async def test_fleet_health_follows_the_cursor_and_counts_crashed_runs(tmp_data_dir, monkeypatch):
    from backend.modules.n8n_proxy import client, coverage

    async def covered(inst):
        return {"status": "full", "affected_workflows": [], "reason": ""}, True

    monkeypatch.setattr(coverage, "probe_data_save_coverage", covered)
    wf_pages = [
        {"data": [{"id": str(i), "active": True} for i in range(250)], "nextCursor": "w2"},
        {"data": [{"id": str(i), "active": False} for i in range(250, 300)], "nextCursor": None},
    ]
    ex_pages = [
        {"data": [{"id": "1", "status": "error", "workflowId": "7"},
                  {"id": "2", "status": "crashed", "workflowId": "7"}],
         "nextCursor": "e2"},
        {"data": [{"id": "3", "status": "success", "workflowId": "8"}], "nextCursor": None},
    ]
    inst = {"id": "inst-x", "name": "x", "url": N8N, "api_key": "k"}
    with respx.mock(assert_all_called=False) as m:
        m.get(f"{N8N}/api/v1/workflows").mock(side_effect=[Response(200, json=p) for p in wf_pages])
        m.get(f"{N8N}/api/v1/executions").mock(side_effect=[Response(200, json=p) for p in ex_pages])
        out, complete = await client._instance_health(inst, exec_limit=50)
    assert complete
    assert out["workflows_total"] == 300 and out["workflows_active"] == 250
    assert out["exec_total"] == 3 and out["exec_error"] == 2
    assert out["unhealthy"] == [{"id": "7", "name": "Unknown", "errors": 2}]


# ── Agent-run counts ─────────────────────────────────────────────────────────


def _run(root: Path, day: str, run_id: str, **progress) -> None:
    d = root / day / run_id
    d.mkdir(parents=True)
    (d / "progress.json").write_text(json.dumps(progress))


def test_agent_run_counts_read_timestamps_not_whole_folders(tmp_path):
    from backend.modules.public_api.summary import _agent_run_counts

    now = datetime(2026, 12, 11, 2, 0, tzinfo=timezone.utc)
    iso = lambda dt: dt.isoformat()  # noqa: E731
    today, yesterday = "2026-12-11", "2026-12-10"
    _run(tmp_path, today, "a", phase="running", started_at=iso(now - timedelta(hours=1)))
    _run(tmp_path, yesterday, "old-fail", phase="failed", started_at=iso(now - timedelta(hours=30)),
         ended_at=iso(now - timedelta(hours=26)))
    _run(tmp_path, yesterday, "new-fail", phase="killed", started_at=iso(now - timedelta(hours=5)),
         ended_at=iso(now - timedelta(hours=4)))
    got = _agent_run_counts(now=now, artifact_root=tmp_path)
    assert got == {"agent_run_count_today": 1, "agent_run_failed_24h": 1, "in_flight_agent_runs": 1}


def test_run_folders_are_named_by_utc_date():
    src = Path(__file__).parent.parent / "backend/modules/execution_contracts/contracts.py"
    assert "date.today()" not in src.read_text()


# ── NUL in span attributes ───────────────────────────────────────────────────


def test_span_attributes_drop_nul_characters():
    from backend.modules.observability.ingest import _encode_attrs

    blob = _encode_attrs({"input": "a\x00b", "nested": {"k\x00": ["x\x00"]}})
    assert "\\u0000" not in blob
    assert json.loads(blob) == {"input": "ab", "nested": {"k": ["x"]}}


async def test_migration_021_skips_a_row_jsonb_cannot_read(test_db):
    from backend.database import get_db

    db = await get_db()
    agent = {"gen_ai.operation.name": "invoke_agent", "n8n.node.type": "agent"}
    sql = "INSERT INTO otel_spans (trace_id, span_id, attributes_json, cost_source, cost_usd) VALUES (?, ?, ?, ?, ?)"
    await db.execute(sql, ("t", "clean", json.dumps(agent), "otel_genai", 1.0))
    await db.execute(sql, ("t", "nul", json.dumps({**agent, "x": "a\x00b"}), "otel_genai", 1.0))
    script = Path(__file__).parent.parent / "backend/migrations/021_otel_agent_span_cost.sql"
    await db.executescript(script.read_text())
    rows = {r["span_id"]: r["cost_usd"] for r in await db.fetch("SELECT span_id, cost_usd FROM otel_spans")}
    assert rows == {"clean": None, "nul": 1.0}


# ── org_id foreign keys ──────────────────────────────────────────────────────


@pytest.mark.parametrize("sql,params", [
    ("INSERT INTO workspaces (id, org_id, name, color) VALUES (?, ?, 'W', '#000')", ("w-x", "no-such-org")),
    ("INSERT INTO instance_groups (id, org_id, name, description, color) VALUES (?, ?, 'G', '', '#000')",
     ("g-x", "no-such-org")),
])
async def test_an_org_id_must_name_an_org(test_db, sql, params):
    from backend.database import get_db

    db = await get_db()
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await db.execute(sql, params)


async def test_the_org_foreign_keys_exist(test_db):
    from backend.database import get_db

    db = await get_db()
    rows = await db.fetch("SELECT conname FROM pg_constraint WHERE conname LIKE '%_org_id_fkey'")
    names = {r["conname"] for r in rows}
    for table in ("workspaces", "ingest_tokens", "instance_groups", "workflow_templates", "template_rollouts"):
        assert f"{table}_org_id_fkey" in names
