"""The fleet simulator (services/fleet-sim) answers like the n8n public API where the dashboard relies on it.

Loaded from its file with a throwaway SQLite path and no added latency.
"""

import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_SRC = Path(__file__).resolve().parent.parent / "services" / "fleet-sim" / "fleet_sim.py"


@pytest.fixture
def sim(tmp_path, monkeypatch):
    monkeypatch.setenv("SIM_DB", str(tmp_path / "fleet.db"))
    monkeypatch.setenv("SIM_LATENCY_MS", "0")
    spec = importlib.util.spec_from_file_location("fleet_sim_under_test", _SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    c = TestClient(mod.app)
    r = c.post("/_sim/instances", json={"instances": [
        {"id": "sim-0001", "api_key": "k1", "customer": "Acme"},
        {"id": "sim-0002", "api_key": "k2", "customer": "Beta"},
    ]})
    assert r.status_code == 200
    yield c
    mod.db.close()


def _h(key="k1"):
    return {"X-N8N-API-KEY": key}


WF = {"name": "Onboarding", "nodes": [{"name": "Start", "type": "n8n-nodes-base.manualTrigger", "parameters": {}}],
      "connections": {}, "settings": {}}


def test_each_instance_has_its_own_key_and_data(sim):
    assert sim.get("/i/sim-0001/api/v1/workflows").status_code == 401
    assert sim.get("/i/sim-0001/api/v1/workflows", headers=_h("k2")).status_code == 401
    assert sim.get("/i/sim-9999/api/v1/workflows", headers=_h()).status_code in (401, 404)
    wid = sim.post("/i/sim-0001/api/v1/workflows", json=WF, headers=_h()).json()["id"]
    assert [w["id"] for w in sim.get("/i/sim-0001/api/v1/workflows", headers=_h()).json()["data"]] == [wid]
    assert sim.get("/i/sim-0002/api/v1/workflows", headers=_h("k2")).json()["data"] == []


def test_read_only_fields_are_refused_like_n8n(sim):
    r = sim.post("/i/sim-0001/api/v1/workflows", json={**WF, "active": True}, headers=_h())
    assert r.status_code == 400
    assert "read-only" in r.json()["message"]


def test_activation_needs_the_credential_on_that_instance(sim):
    node = {"name": "CRM", "type": "n8n-nodes-base.httpRequest", "parameters": {},
            "credentials": {"httpHeaderAuth": {"id": "missing", "name": "CRM key"}}}
    wf_body = {**WF, "nodes": WF["nodes"] + [node]}
    wid = sim.post("/i/sim-0001/api/v1/workflows", json=wf_body, headers=_h()).json()["id"]
    assert sim.post(f"/i/sim-0001/api/v1/workflows/{wid}/activate", headers=_h()).status_code == 400

    cid = sim.post("/i/sim-0001/api/v1/credentials", headers=_h(),
                   json={"name": "CRM key", "type": "httpHeaderAuth", "data": {"name": "x", "value": "y"}}).json()["id"]
    node["credentials"]["httpHeaderAuth"]["id"] = cid
    wf = sim.get(f"/i/sim-0001/api/v1/workflows/{wid}", headers=_h()).json()
    body = {k: wf[k] for k in ("name", "connections", "settings")}
    assert sim.put(f"/i/sim-0001/api/v1/workflows/{wid}", headers=_h(),
                   json={**body, "nodes": WF["nodes"] + [node]}).status_code == 200
    assert sim.post(f"/i/sim-0001/api/v1/workflows/{wid}/activate", headers=_h()).json()["active"] is True

    # An active workflow has executions; a detail names its workflow, and a delete sticks.
    runs = sim.get("/i/sim-0001/api/v1/executions", headers=_h()).json()["data"]
    assert runs and {e["workflowId"] for e in runs} == {wid}
    detail = sim.get(f"/i/sim-0001/api/v1/executions/{runs[0]['id']}", headers=_h()).json()
    assert detail["workflowData"]["name"] == "Onboarding"
    assert sim.delete(f"/i/sim-0001/api/v1/executions/{runs[0]['id']}", headers=_h()).status_code == 200
    assert runs[0]["id"] not in {e["id"] for e in sim.get("/i/sim-0001/api/v1/executions", headers=_h()).json()["data"]}
    assert sim.delete(f"/i/sim-0001/api/v1/executions/{runs[0]['id']}", headers=_h()).status_code == 404

    # An active workflow cannot be deleted; deactivate first, as n8n requires.
    assert sim.delete(f"/i/sim-0001/api/v1/workflows/{wid}", headers=_h()).status_code == 409
    sim.post(f"/i/sim-0001/api/v1/workflows/{wid}/deactivate", headers=_h())
    assert sim.delete(f"/i/sim-0001/api/v1/workflows/{wid}", headers=_h()).status_code == 200

    # Executions exist for active workflows only.
    assert sim.get("/i/sim-0001/api/v1/executions", headers=_h()).json()["data"] == []


def test_list_pages_with_a_cursor(sim):
    for n in range(5):
        sim.post("/i/sim-0001/api/v1/workflows", json={**WF, "name": f"W{n}"}, headers=_h())
    first = sim.get("/i/sim-0001/api/v1/workflows?limit=3", headers=_h()).json()
    assert len(first["data"]) == 3 and first["nextCursor"]
    rest = sim.get(f"/i/sim-0001/api/v1/workflows?limit=3&cursor={first['nextCursor']}", headers=_h()).json()
    assert len(rest["data"]) == 2 and not rest["nextCursor"]


def test_modes_take_an_instance_down_and_bring_it_back(sim):
    assert sim.post("/_sim/instances/sim-0001/mode", json={"mode": "down"}).json()["ok"]
    assert sim.get("/i/sim-0001/api/v1/workflows", headers=_h()).status_code == 503
    assert sim.get("/i/sim-0002/api/v1/workflows", headers=_h("k2")).status_code == 200
    sim.post("/_sim/instances/sim-0001/mode", json={"mode": "ok"})
    assert sim.get("/i/sim-0001/api/v1/workflows", headers=_h()).status_code == 200
    assert sim.post("/_sim/instances/sim-0001/mode", json={"mode": "on-fire"}).status_code == 400


def test_health_and_metrics_answer_without_a_key(sim):
    assert sim.get("/i/sim-0001/healthz").status_code == 200
    assert "n8n_version_info" in sim.get("/i/sim-0001/metrics").text


def test_clear_by_prefix(sim):
    assert sim.delete("/_sim/instances", params={"prefix": "sim-"}).json()["removed"] == 2
    assert sim.get("/_sim/health").json()["instances"] == 0


async def test_the_instance_list_marks_simulated_instances(client):
    from backend.config import add_instance, load_config, save_config

    add_instance({"id": "real01", "name": "Real", "url": "http://n8n.test:5678", "api_key": "key-1234567890"})
    add_instance({"id": "sim-0001", "name": "SIM 0001", "url": "http://fleet-sim:5678/i/sim-0001",
                  "api_key": "key-1234567890"})
    config = load_config()
    next(i for i in config["instances"] if i["id"] == "sim-0001")["simulated"] = True
    save_config(config)

    rows = {r["id"]: r for r in (await client.get("/api/n8n/instances")).json()["instances"]}
    assert rows["sim-0001"]["simulated"] is True
    assert rows["real01"]["simulated"] is False
