"""Insights follow the caller's scope and read executions from the instances in it (issue #19)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx


def _runs(*statuses: str) -> httpx.Response:
    now = datetime.now(timezone.utc)
    rows = []
    for i, status in enumerate(statuses):
        started = (now - timedelta(minutes=5 + i)).isoformat().replace("+00:00", "Z")
        stopped = (now - timedelta(minutes=4 + i)).isoformat().replace("+00:00", "Z")
        rows.append({"id": str(i + 1), "workflowId": "wf1", "status": status, "finished": status != "running",
                     "startedAt": started, "stoppedAt": stopped, "mode": "trigger"})
    return httpx.Response(200, json={"data": rows, "nextCursor": None})


_WORKFLOWS = httpx.Response(200, json={"data": [{"id": "wf1", "name": "Flow", "active": True}], "nextCursor": None})


@pytest.fixture()
async def fleet(tmp_data_dir, test_db):
    """`n8n-a` in the Acme workspace, `n8n-b` in default and active."""
    from backend import workspace_records
    from backend.config import load_config, save_config
    from backend.modules.errors import collector
    from backend.modules.insights import aggregator
    from backend.modules.n8n_proxy import cache as n8n_cache

    acme = (await workspace_records.create(test_db, org_id="default", name="Acme"))["id"]
    empty = (await workspace_records.create(test_db, org_id="default", name="Empty"))["id"]
    config = load_config()
    config["instances"] = [
        {"id": "n8n-a", "name": "Acme n8n", "url": "http://a.test", "api_key": "ka", "workspace_id": acme},
        {"id": "n8n-b", "name": "House n8n", "url": "http://b.test", "api_key": "kb"},
    ]
    config["active_instance"] = "n8n-b"
    save_config(config)
    for instance_id, message in (("n8n-a", "acme boom"), ("n8n-b", "house boom"), ("n8n-b", "house boom 2")):
        await collector.store_error({"workflow_id": "wf1", "error_message": message, "instance_id": instance_id})
    aggregator.invalidate()
    n8n_cache.invalidate("test")
    yield {"acme": acme, "empty": empty}
    aggregator.invalidate()
    n8n_cache.invalidate("test")


def _mock_n8n():
    for host in ("a", "b"):
        respx.get(f"http://{host}.test/api/v1/workflows").mock(return_value=_WORKFLOWS)
    a = respx.get("http://a.test/api/v1/executions").mock(return_value=_runs("success", "error", "error"))
    b = respx.get("http://b.test/api/v1/executions").mock(return_value=_runs("success"))
    return a, b


@respx.mock
async def test_a_named_instance_reads_its_own_executions_not_the_active_ones(client, fleet):
    a, b = _mock_n8n()
    body = (await client.get("/api/insights", params={"instance_id": "n8n-a"})).json()
    assert body["instance_id"] == "n8n-a"
    assert body["summary"]["total_executions"] == 3 and body["summary"]["error"] == 2
    assert body["summary"]["local_errors"] == 1
    assert a.called and not b.called


@respx.mock
async def test_active_is_the_active_instance(client, fleet):
    a, b = _mock_n8n()
    body = (await client.get("/api/insights")).json()
    assert body["instance_id"] == "n8n-b"
    assert body["summary"]["total_executions"] == 1 and body["summary"]["local_errors"] == 2
    assert b.called and not a.called


@respx.mock
async def test_all_under_a_workspace_is_the_instances_of_that_workspace(client, fleet):
    a, b = _mock_n8n()
    body = (await client.get("/api/insights", params={"instance_id": "all"},
                             headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert body["summary"]["total_executions"] == 3
    assert body["summary"]["local_errors"] == 1
    assert [row["errors"] for row in body["top_local_errors"]] == [1]
    assert a.called and not b.called


@respx.mock
async def test_all_without_a_scope_covers_every_instance(client, fleet):
    a, b = _mock_n8n()
    body = (await client.get("/api/insights", params={"instance_id": "all"})).json()
    assert body["summary"]["total_executions"] == 4 and body["summary"]["local_errors"] == 3
    assert a.called and b.called


@respx.mock
async def test_an_instance_outside_the_workspace_is_a_404(client, fleet):
    a, b = _mock_n8n()
    resp = await client.get("/api/insights", params={"instance_id": "n8n-b"},
                            headers={"X-AGD-Workspace": fleet["acme"]})
    assert resp.status_code == 404
    assert not a.called and not b.called


@respx.mock
async def test_the_active_instance_outside_the_workspace_falls_back_to_the_workspace(client, fleet):
    a, b = _mock_n8n()
    body = (await client.get("/api/insights", headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert body["summary"]["total_executions"] == 3 and body["summary"]["local_errors"] == 1
    assert a.called and not b.called


@respx.mock
async def test_an_empty_workspace_shows_nothing(client, fleet):
    a, b = _mock_n8n()
    body = (await client.get("/api/insights", params={"instance_id": "all"},
                             headers={"X-AGD-Workspace": fleet["empty"]})).json()
    assert body["summary"]["total_executions"] == 0 and body["summary"]["local_errors"] == 0
    assert not a.called and not b.called


async def test_an_unknown_workspace_is_refused(client, fleet):
    resp = await client.get("/api/insights", headers={"X-AGD-Workspace": "ws_gone"})
    assert resp.status_code == 400
    assert (await client.post("/api/insights/refresh", headers={"X-AGD-Workspace": "ws_gone"})).status_code == 400


@respx.mock
async def test_two_scopes_do_not_share_a_cache_entry(client, fleet):
    _mock_n8n()
    acme = (await client.get("/api/insights", params={"instance_id": "all"},
                             headers={"X-AGD-Workspace": fleet["acme"]})).json()
    everything = (await client.get("/api/insights", params={"instance_id": "all"})).json()
    assert acme["summary"]["total_executions"] == 3 and everything["summary"]["total_executions"] == 4
    again = (await client.get("/api/insights", params={"instance_id": "all"},
                              headers={"X-AGD-Workspace": fleet["acme"]})).json()
    assert again["_cached"] is True and again["summary"]["total_executions"] == 3


@respx.mock
async def test_refresh_drops_the_cache_and_checks_the_scope(client, fleet):
    _mock_n8n()
    await client.get("/api/insights", params={"instance_id": "n8n-a"})
    out_of_scope = await client.post("/api/insights/refresh", params={"instance_id": "n8n-b"},
                                     headers={"X-AGD-Workspace": fleet["acme"]})
    assert out_of_scope.status_code == 404
    dropped = (await client.post("/api/insights/refresh", params={"range": "24h"})).json()
    assert dropped == {"dropped": 1, "ok": True}
    assert (await client.get("/api/insights", params={"instance_id": "n8n-a"})).json()["_cached"] is False


def test_refresh_drops_only_the_callers_org():
    from backend.modules.insights import aggregator

    aggregator.invalidate()
    for org in ("org-1", "org-2"):
        aggregator._cache[(org, "id:x|", "24h")] = aggregator._CacheEntry(at=0.0, payload={})
    try:
        assert aggregator.invalidate_org("org-1") == 1
        assert list(aggregator._cache) == [("org-2", "id:x|", "24h")]
    finally:
        aggregator.invalidate()
