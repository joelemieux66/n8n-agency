"""Workspaces phase 0: the record, request-scoped resolution, and the audit field.

Named `workspace_scope` rather than `workspaces` because `test_workspace_tools.py`
already covers the Harness vault, which is also called the workspace. The noun
collision is recorded in the spec's open decisions. Since login spec phase 6 the
record lives in Postgres (backend/workspace_records.py); org behaviour is in
tests/test_auth_phase6.py.
"""

from __future__ import annotations

import json
import logging

import pytest
from fastapi import HTTPException
from starlette.requests import Request


def _request(path: str = "/api/errors", headers: dict | None = None) -> Request:
    """A bare Starlette request, enough for header and query resolution."""
    path, _, query = path.partition("?")
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "method": "GET", "path": path, "headers": raw,
                    "query_string": query.encode()})


async def _ws(db, name: str, color: str = "", org_id: str = "default") -> dict:
    from backend import workspace_records

    return await workspace_records.create(db, org_id=org_id, name=name, color=color)


def _seed_instance(instance_id: str, workspace_id: str | None = None) -> None:
    from backend.config import load_config, save_config

    config = load_config()
    inst = {"id": instance_id, "name": instance_id, "url": "http://n8n", "api_key": ""}
    if workspace_id is not None:
        inst["workspace_id"] = workspace_id
    config.setdefault("instances", []).append(inst)
    save_config(config)


# ── The record ──────────────────────────────────────────────────────────────


def test_default_workspace_exists_without_any_config(tmp_data_dir):
    from backend.config import DEFAULT_WORKSPACE_ID, get_workspaces

    workspaces = get_workspaces()
    assert [w["id"] for w in workspaces] == [DEFAULT_WORKSPACE_ID]
    assert workspaces[0]["name"] == "Default"


async def test_create_rename_and_recolour(test_db):
    from backend import workspace_records
    from backend.config import get_workspace, get_workspaces

    created = await _ws(test_db, "Acme Corp", color="#4c8bf5")
    assert created["id"] == "ws_acme_corp" and created["org_id"] == "default"
    assert [w["id"] for w in get_workspaces()] == ["default", "ws_acme_corp"]

    await workspace_records.update(test_db, created["id"], name="Acme")
    assert get_workspace("ws_acme_corp")["name"] == "Acme"
    # A rename with no colour keeps the one it had.
    assert get_workspace("ws_acme_corp")["color"] == "#4c8bf5"
    # The table is the record: a fresh copy reads the same.
    await workspace_records.refresh(test_db)
    assert get_workspace("ws_acme_corp")["name"] == "Acme"


async def test_the_default_workspace_can_be_renamed(test_db):
    from backend import workspace_records
    from backend.config import get_workspace, get_workspaces

    await workspace_records.update(test_db, "default", name="Internal")
    assert get_workspace("default")["name"] == "Internal"
    # Still first and still the id everything falls back to.
    assert get_workspaces()[0]["id"] == "default"


async def test_same_name_twice_gets_distinct_ids(test_db):
    first = await _ws(test_db, "Acme")
    second = await _ws(test_db, "Acme")
    assert first["id"] == "ws_acme" and second["id"] == "ws_acme_2"


async def test_a_workspace_needs_a_name(test_db):
    with pytest.raises(ValueError):
        await _ws(test_db, "   ")


async def test_delete_refuses_default_unknown_and_non_empty(test_db):
    from backend import workspace_records
    from backend.config import get_workspaces

    ws = await _ws(test_db, "Acme")
    _seed_instance("n8n-1", ws["id"])

    with pytest.raises(ValueError, match="default"):
        await workspace_records.archive(test_db, "default")
    with pytest.raises(ValueError, match="Unknown"):
        await workspace_records.archive(test_db, "ws_nope")
    with pytest.raises(ValueError, match="instance"):
        await workspace_records.archive(test_db, ws["id"])

    from backend.config import set_instance_workspace

    set_instance_workspace("n8n-1", "default")
    await workspace_records.archive(test_db, ws["id"])
    assert [w["id"] for w in get_workspaces()] == ["default"]
    # An archived id is never reissued.
    assert (await _ws(test_db, "Acme"))["id"] == "ws_acme_2"


# ── Instances in a workspace ────────────────────────────────────────────────


def test_missing_or_unknown_workspace_on_an_instance_reads_as_default(tmp_data_dir):
    from backend.config import DEFAULT_WORKSPACE_ID, get_instance_by_id, workspace_of

    _seed_instance("n8n-1")                       # older config.json, no field
    _seed_instance("n8n-2", "ws_deleted")         # workspace removed since
    assert workspace_of(get_instance_by_id("n8n-1")) == DEFAULT_WORKSPACE_ID
    assert workspace_of(get_instance_by_id("n8n-2")) == DEFAULT_WORKSPACE_ID


async def test_instance_ids_in_scope(test_db):
    from backend.config import ALL_WORKSPACES, instance_ids_in

    ws = await _ws(test_db, "Acme")
    _seed_instance("n8n-1", ws["id"])
    _seed_instance("n8n-2")
    empty = await _ws(test_db, "Empty")

    assert instance_ids_in(ws["id"]) == ["n8n-1"]
    assert instance_ids_in("default") == ["n8n-2"]
    assert instance_ids_in(empty["id"]) == []
    assert sorted(instance_ids_in(ALL_WORKSPACES)) == ["n8n-1", "n8n-2"]


async def test_moving_an_instance(test_db):
    from backend.config import get_instance_by_id, set_instance_workspace, workspace_of

    ws = await _ws(test_db, "Acme")
    _seed_instance("n8n-1")
    assert set_instance_workspace("n8n-1", ws["id"]) is True
    assert workspace_of(get_instance_by_id("n8n-1")) == ws["id"]
    assert set_instance_workspace("nope", ws["id"]) is False
    with pytest.raises(ValueError, match="Unknown"):
        set_instance_workspace("n8n-1", "ws_nope")


# ── Request-scoped resolution ───────────────────────────────────────────────


def test_no_scope_is_fleet_wide(tmp_data_dir):
    from backend.config import ALL_WORKSPACES
    from backend.workspaces import resolve

    assert resolve(_request()) == ALL_WORKSPACES
    assert resolve(_request(headers={"X-AGD-Workspace": "all"})) == ALL_WORKSPACES


async def test_header_and_query_resolution(test_db):
    from backend.workspaces import resolve

    a = (await _ws(test_db, "Acme"))["id"]
    b = (await _ws(test_db, "Beta"))["id"]
    assert resolve(_request(headers={"X-AGD-Workspace": a})) == a
    # The query parameter wins, so a link can carry its own scope.
    assert resolve(_request(f"/api/errors?workspace={b}", {"X-AGD-Workspace": a})) == b


def test_unknown_scope_is_a_400_not_a_silent_widening(tmp_data_dir):
    from backend.workspaces import resolve

    with pytest.raises(HTTPException) as err:
        resolve(_request(headers={"X-AGD-Workspace": "ws_gone"}))
    assert err.value.status_code == 400


async def test_scope_filter_distinguishes_fleet_wide_from_empty(test_db):
    from backend.config import ALL_WORKSPACES
    from backend.workspaces import in_scope, scope_filter

    ws = (await _ws(test_db, "Acme"))["id"]
    _seed_instance("n8n-1", ws)
    _seed_instance("n8n-2")

    assert scope_filter(ALL_WORKSPACES) is None       # no WHERE clause
    assert scope_filter(ws) == ["n8n-1"]
    assert scope_filter((await _ws(test_db, "Empty"))["id"]) == []   # filters everything out
    assert in_scope("n8n-2", ALL_WORKSPACES) and not in_scope("n8n-2", ws)


async def test_the_dependency_records_the_scope_on_audit_lines(test_db, caplog):
    from backend import audit
    from backend.workspaces import current_workspace

    ws = (await _ws(test_db, "Acme"))["id"]
    with audit.with_scope("all"):
        assert await current_workspace(_request(headers={"X-AGD-Workspace": ws})) == ws
        with caplog.at_level(logging.WARNING, logger="agd.audit"):
            audit.record("test.event", instance="n8n-1")
    assert f"scope={ws}" in caplog.text


def test_scope_defaults_to_all_when_nothing_set():
    from backend import audit

    with audit.with_scope(""):
        assert audit.scope() == "all"


def test_the_scope_header_survives_the_community_module_strip():
    """It is a view scope, not an identity claim, so the module strip keeps it."""
    from backend.modules._runtime import identity

    scope = {"headers": [(b"x-agd-user", b"spoofed"), (b"x-agd-workspace", b"ws_acme"),
                         (b"authorization", b"Bearer x")]}
    identity.strip_trusted_headers(scope)
    assert dict(scope["headers"]) == {b"x-agd-workspace": b"ws_acme", b"authorization": b"Bearer x"}


# ── Migration 007 ───────────────────────────────────────────────────────────


async def test_agent_runs_carry_the_scope_they_were_started_under(test_db):
    from backend.modules.langgraph_agent import storage

    run = await storage.create_run("error-triage", "latest", "", "claude-haiku-4-5",
                                   workspace_id="ws_acme")
    assert run["workspace_id"] == "ws_acme"
    assert (await storage.list_runs())[0]["workspace_id"] == "ws_acme"
    # Unscoped callers (a script, the MCP server) still work.
    plain = await storage.create_run("health-reporter", "latest", "", "claude-haiku-4-5")
    assert plain["workspace_id"] == "all"


async def test_existing_runs_backfill_to_default(test_db):
    await test_db.execute(
        "INSERT INTO langgraph_runs (id, agent_id, target, workspace_id) VALUES (?, ?, ?, '')",
        ("legacy-run", "error-triage", "latest"),
    )
    await test_db.commit()
    # Re-running the migration is a no-op on the column but backfills the row,
    # which is what an upgrade of a live install does.
    from backend.db import run_migrations

    await test_db.execute("DELETE FROM schema_migrations WHERE version = '007'")
    await test_db.commit()
    applied = await run_migrations(test_db)
    assert "007" in json.dumps(applied)
    rows = await test_db.fetch("SELECT workspace_id FROM langgraph_runs WHERE id = 'legacy-run'")
    assert rows[0]["workspace_id"] == "default"
