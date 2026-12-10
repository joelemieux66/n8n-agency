"""Public API agent endpoints: list, start a run (trigger scope), read a run (CE b762317 parity)."""

import importlib

import pytest

from backend.auth import api_keys


@pytest.fixture()
async def keys(test_db):
    from backend.auth import store

    await store.ensure_org(test_db, "default", "Default")
    read, _ = await api_keys.create(test_db, org_id="default", name="r", scopes=["read"])
    trig, _ = await api_keys.create(test_db, org_id="default", name="t", scopes=["trigger"])
    admin, _ = await api_keys.create(test_db, org_id="default", name="a", scopes=["admin"])
    await test_db.commit()
    return {"read": {"X-API-Key": read}, "trigger": {"X-API-Key": trig}, "admin": {"X-API-Key": admin}}


async def test_list_agents(client, keys):
    body = (await client.get("/api/v1/agents", headers=keys["read"])).json()
    assert body["default"] == "error-triage"
    assert any(a["id"] == "error-triage" for a in body["agents"])


async def test_start_needs_trigger_scope_and_runs(client, keys, monkeypatch):
    runner = importlib.import_module("backend.modules.langgraph_agent.runner")
    started = []

    async def fake_run(run_id, agent_id, error_id, prompt):
        started.append((agent_id, prompt))

    monkeypatch.setattr(runner, "run", fake_run)
    monkeypatch.setattr(runner, "_live_run_id", None)

    denied = await client.post("/api/v1/agents/error-triage/runs", json={"prompt": "x"}, headers=keys["read"])
    assert denied.status_code == 403
    assert (await client.post("/api/v1/agents/error-triage/runs", json={}, headers=keys["trigger"])).status_code == 403
    r = await client.post("/api/v1/agents/error-triage/runs", json={"prompt": "check fleet"}, headers=keys["admin"])
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert started == [("error-triage", "check fleet")]

    busy = await client.post("/api/v1/agents/error-triage/runs", json={}, headers=keys["admin"])
    assert busy.status_code == 409
    assert (await client.get(f"/api/v1/agents/runs/{run_id}", headers=keys["read"])).status_code == 403
    got = await client.get(f"/api/v1/agents/runs/{run_id}", headers=keys["admin"])
    assert got.status_code == 200 and got.json()["id"] == run_id


async def test_unknown_agent_and_run(client, keys, monkeypatch):
    runner = importlib.import_module("backend.modules.langgraph_agent.runner")
    monkeypatch.setattr(runner, "_live_run_id", None)
    assert (await client.post("/api/v1/agents/nope/runs", json={}, headers=keys["admin"])).status_code == 404
    assert (await client.get("/api/v1/agents/runs/nope", headers=keys["admin"])).status_code == 404
