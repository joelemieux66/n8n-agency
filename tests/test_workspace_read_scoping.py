"""Workspaces phase 1: what each read route returns under a scope.

The contract every test here defends: no header means fleet-wide (exactly the
behaviour before workspaces), a workspace narrows to its instances, and an
empty workspace shows nothing rather than everything.

Spec: docs/specs/2026-09-07-workspaces-and-tenancy.md
"""

from __future__ import annotations

import pytest


@pytest.fixture()
async def fleet(tmp_data_dir, test_db):
    """Two instances in two workspaces, `n8n-a` in Acme and `n8n-b` in default."""
    from backend import workspace_records
    from backend.config import load_config, save_config

    acme = (await workspace_records.create(test_db, org_id="default", name="Acme"))["id"]
    config = load_config()
    config["instances"] = [
        {"id": "n8n-a", "name": "Acme n8n", "url": "http://a", "api_key": "", "workspace_id": acme},
        {"id": "n8n-b", "name": "House n8n", "url": "http://b", "api_key": ""},
    ]
    config["active_instance"] = "n8n-b"
    save_config(config)
    return {"acme": acme, "empty": (await workspace_records.create(test_db, org_id="default", name="Empty"))["id"]}


async def _seed_errors(_client):
    """Straight through the collector: the webhook model drops instance_id and
    stamps the active instance, which is exactly what these tests must not use."""
    from backend.modules.errors import collector

    for instance_id, message in (("n8n-a", "acme boom"), ("n8n-b", "house boom")):
        await collector.store_error({"workflow_id": "wf1", "error_message": message,
                                     "instance_id": instance_id})


# ── Instances ───────────────────────────────────────────────────────────────


async def test_instance_list_narrows_to_the_scope(client, fleet):
    everything = (await client.get("/api/n8n/instances")).json()
    assert {i["id"] for i in everything["instances"]} == {"n8n-a", "n8n-b"}
    assert everything["workspace"] == "all"

    scoped = (await client.get("/api/n8n/instances", headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert [i["id"] for i in scoped["instances"]] == ["n8n-a"]
    assert scoped["instances"][0]["workspace_id"] == fleet["acme"]

    empty = (await client.get("/api/n8n/instances", headers={"X-AGD-Workspace": fleet["empty"]})).json()
    assert empty["instances"] == []


async def test_an_unknown_scope_is_refused(client, fleet):
    resp = await client.get("/api/n8n/instances", headers={"X-AGD-Workspace": "ws_gone"})
    assert resp.status_code == 400


# ── Errors ──────────────────────────────────────────────────────────────────


async def test_errors_scope_to_the_workspace(client, fleet):
    await _seed_errors(client)

    everything = (await client.get("/api/errors", params={"instance_id": "all"})).json()
    assert len(everything["errors"]) == 2

    acme = (await client.get("/api/errors", params={"instance_id": "all"},
                             headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert [e["error_message"] for e in acme["errors"]] == ["acme boom"]
    assert acme["count_24h"] == 1
    assert acme["workspace"] == fleet["acme"]


async def test_an_empty_workspace_shows_no_errors_not_every_error(client, fleet):
    await _seed_errors(client)
    data = (await client.get("/api/errors", params={"instance_id": "all"},
                             headers={"X-AGD-Workspace": fleet["empty"]})).json()
    assert data["errors"] == [] and data["count_24h"] == 0


async def test_the_global_active_instance_does_not_leak_across_scopes(client, fleet):
    """`n8n-b` is active and lives in default, so under Acme the default view
    falls back to Acme's instances rather than showing another workspace."""
    await _seed_errors(client)
    data = (await client.get("/api/errors", headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert [e["error_message"] for e in data["errors"]] == ["acme boom"]


async def test_an_out_of_scope_instance_filter_is_a_404(client, fleet):
    resp = await client.get("/api/errors", params={"instance_id": "n8n-b"},
                            headers={"X-AGD-Workspace": fleet["acme"]})
    assert resp.status_code == 404


async def test_grouped_errors_scope_too(client, fleet):
    await _seed_errors(client)
    data = (await client.get("/api/errors/grouped", params={"instance_id": "all"},
                             headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert [g["instance_id"] for g in data["groups"]] == ["n8n-a"]


# ── Agent runs ──────────────────────────────────────────────────────────────


async def test_agent_runs_scope_to_the_run_they_were_started_under(install_admin_client, fleet, test_db):
    client = install_admin_client
    from backend.modules.langgraph_agent import storage

    mine = await storage.create_run("error-triage", "latest", "", "m", workspace_id=fleet["acme"])
    fleetwide = await storage.create_run("error-triage", "latest", "", "m")

    scoped = (await client.get("/api/langgraph/runs", headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert [r["id"] for r in scoped["runs"]] == [mine["id"]]

    everything = (await client.get("/api/langgraph/runs")).json()
    assert {r["id"] for r in everything["runs"]} == {mine["id"], fleetwide["id"]}

    detail = await client.get(f"/api/langgraph/runs/{fleetwide['id']}",
                              headers={"X-AGD-Workspace": fleet["acme"]})
    assert detail.status_code == 404


# ── Promotion runs ──────────────────────────────────────────────────────────


async def test_promotion_runs_are_in_scope_from_either_end(client, fleet, test_db):
    from backend.modules.n8n_promote import storage

    crossing = await storage.create_run({"id": "n8n-b", "name": "House"}, {"id": "n8n-a", "name": "Acme"}, False)
    house_only = await storage.create_run({"id": "n8n-b", "name": "House"}, {"id": "n8n-b", "name": "House"}, False)

    acme = (await client.get("/api/promote/runs", headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert [r["id"] for r in acme["runs"]] == [crossing]

    assert {r["id"] for r in (await client.get("/api/promote/runs")).json()["runs"]} == {crossing, house_only}

    detail = await client.get(f"/api/promote/runs/{house_only}", headers={"X-AGD-Workspace": fleet["acme"]})
    assert detail.status_code == 404


# ── Status and the workspace list ───────────────────────────────────────────


async def test_status_reports_the_scope_and_whether_the_active_instance_is_in_it(client, fleet):
    house = (await client.get("/api/status")).json()
    assert house["workspace"] == "all" and house["active_instance_in_scope"] is True

    acme = (await client.get("/api/status", headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert acme["workspace"] == fleet["acme"]
    assert acme["active_instance_in_scope"] is False


async def test_the_workspace_list_carries_counts_and_the_current_scope(client, fleet):
    data = (await client.get("/api/workspaces", headers={"X-AGD-Workspace": fleet["acme"]})).json()
    counts = {w["id"]: w["instance_count"] for w in data["workspaces"]}
    assert counts == {"default": 1, fleet["acme"]: 1, fleet["empty"]: 0}
    assert data["current"] == fleet["acme"]
    # The switcher has to show the scopes you are not in.
    assert data["workspaces"][0]["id"] == "default"


# ── Mutations (phase 2) ─────────────────────────────────────────────────────


async def test_create_rename_and_delete_over_http(client, fleet):
    created = (await client.post("/api/workspaces", json={"name": "Beta", "color": "#60a5fa"})).json()
    assert created["workspace"]["id"] == "ws_beta"
    assert created["workspace"]["instance_count"] == 0

    renamed = (await client.put("/api/workspaces/ws_beta", json={"name": "Beta Corp"})).json()
    assert renamed["workspace"]["name"] == "Beta Corp"
    # A rename with no colour keeps the one it had.
    assert renamed["workspace"]["color"] == "#60a5fa"

    assert (await client.delete("/api/workspaces/ws_beta")).status_code == 200
    listed = (await client.get("/api/workspaces")).json()["workspaces"]
    assert "ws_beta" not in [w["id"] for w in listed]


async def test_a_workspace_needs_a_name_over_http(client, fleet):
    assert (await client.post("/api/workspaces", json={"name": "  "})).status_code == 400


async def test_delete_refuses_default_and_occupied_workspaces(client, fleet):
    assert (await client.delete("/api/workspaces/default")).status_code == 400
    occupied = await client.delete(f"/api/workspaces/{fleet['acme']}")
    assert occupied.status_code == 400
    assert "instance" in occupied.json()["detail"]


async def test_moving_an_instance_between_workspaces(client, fleet):
    resp = await client.put("/api/n8n/instances/n8n-b/workspace", json={"workspace_id": fleet["acme"]})
    assert resp.status_code == 200

    scoped = (await client.get("/api/n8n/instances", headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert {i["id"] for i in scoped["instances"]} == {"n8n-a", "n8n-b"}
    assert (await client.get("/api/n8n/instances",
                             headers={"X-AGD-Workspace": "default"})).json()["instances"] == []


async def test_moving_into_an_unknown_workspace_is_refused(client, fleet):
    assert (await client.put("/api/n8n/instances/n8n-a/workspace",
                             json={"workspace_id": "ws_gone"})).status_code == 400
    assert (await client.put("/api/n8n/instances/nope/workspace",
                             json={"workspace_id": fleet["acme"]})).status_code == 404
