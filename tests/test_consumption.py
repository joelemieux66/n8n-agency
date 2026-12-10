"""Consumption meter: the arithmetic, the community path, and the API."""

import time

import pytest
import respx
from httpx import Response

from backend.config import add_instance, get_instance_by_id
from backend.modules.insights import consumption

N8N = "http://n8n.test:5678"
DAY = 86_400


@pytest.fixture()
def instance(tmp_data_dir):
    add_instance({"id": "inst-ce", "name": "ce", "url": N8N, "api_key": "k"})
    return get_instance_by_id("inst-ce")


def _snap(instance_id, successful, total, failed, status="reporting"):
    return {"instance_id": instance_id, "reporting_status": status, "successful": successful, "total": total,
            "failed": failed, "synced_at": int(time.time())}


def test_meter_pools_reporting_instances_and_projects_run_out():
    now = 1_760_000_000
    allowance = {"allowance_executions": 100_000, "period_start": now - 30 * DAY, "period_days": 365,
                 "baseline_successful": None, "baseline_as_of": None}
    snaps = [_snap("a", 20_000, 21_000, 1_000), _snap("b", 10_000, 10_000, 0),
             _snap("c", 999, 999, 0, "error")]
    buckets = [{"bucket_start": now - 30 * DAY, "bucket_end": now, "successful": 30_000, "total": 31_000,
                "failed": 1_000}]
    out = consumption.compute(allowance, snaps, buckets, now)
    m, p = out["meter"], out["pace"]
    assert m["used_successful"] == 30_000 and m["remaining"] == 70_000 and m["percent_used"] == 0.3
    assert m["failure_rate"] == pytest.approx(1_000 / 31_000)
    assert p["burn_rate_per_day"] == pytest.approx(1_000)
    assert p["projected_run_out"] == pytest.approx(now + 70 * DAY, abs=DAY)
    assert p["pace_delta"] > 0  # ahead of the ideal pace


def test_meter_without_reporting_instances_is_null_not_zero():
    out = consumption.compute({"allowance_executions": 100, "period_start": 0, "period_days": 30,
                               "baseline_successful": None, "baseline_as_of": None},
                              [_snap("a", None, None, None, "error")], [], 10 * DAY)
    assert out["meter"]["used_successful"] is None and out["pace"]["projected_run_out"] is None


def test_baseline_moves_the_anchor():
    now = 100 * DAY
    allowance = {"allowance_executions": 1000, "period_start": 0, "period_days": 365,
                 "baseline_successful": 400, "baseline_as_of": 50 * DAY}
    out = consumption.compute(allowance, [_snap("a", 100, 100, 0)], [], now)
    assert out["meter"]["used_successful"] == 500 and out["meter"]["baseline_applied"] is True


def _exec(i, status, started):
    return {"id": str(i), "status": status, "mode": "trigger", "startedAt": started, "workflowId": "wf1"}


class TestApi:
    @respx.mock
    async def test_community_path_counts_executions_and_reports(self, client, instance):
        now = int(time.time())
        iso = lambda ts: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))  # noqa: E731
        items = [_exec(1, "success", iso(now - 100)), _exec(2, "error", iso(now - 200)),
                 _exec(3, "success", iso(now - 300)), _exec(4, "success", iso(now - 400 * DAY))]
        respx.get(f"{N8N}/api/v1/executions").mock(return_value=Response(200, json={"data": items, "nextCursor": None}))
        r = await client.put("/api/insights/consumption/allowances/fleet/all",
                             json={"allowance_executions": 1000, "period_start": now - 10 * DAY, "period_days": 365})
        assert r.status_code == 200
        r = await client.post("/api/insights/consumption/refresh")
        assert r.status_code == 200 and r.json()["instances"][0]["status"] == "reporting"
        s = (await client.get("/api/insights/consumption/summary")).json()
        assert s["meter"]["used_successful"] == 2 and s["meter"]["failed"] == 1 and s["estimate"] is True
        assert s["instances"][0]["reporting_status"] == "reporting" and s["instances"][0]["path"] == "community"
        t = (await client.get("/api/insights/consumption/trend")).json()
        assert t["points"] and t["ideal"]["allowance"] == 1000
        assert (await client.get("/api/insights/consumption/allowances")).json()["allowances"][0]["scope_id"] == "all"

    @respx.mock
    async def test_failed_refresh_keeps_last_good_flagged_stale(self, client, instance):
        now = int(time.time())
        iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - 60))
        respx.get(f"{N8N}/api/v1/executions").mock(
            return_value=Response(200, json={"data": [_exec(1, "success", iso)], "nextCursor": None}))
        await client.post("/api/insights/consumption/refresh")
        respx.get(f"{N8N}/api/v1/executions").mock(return_value=Response(500, text="down"))
        await client.post("/api/insights/consumption/refresh")
        s = (await client.get("/api/insights/consumption/summary")).json()
        assert s["instances"][0]["reporting_status"] == "stale" and s["instances"][0]["successful"] == 1
        assert s["meter"]["stale"] is True

    async def test_allowance_validation(self, client, instance):
        r = await client.put("/api/insights/consumption/allowances/fleet/all",
                             json={"allowance_executions": 0, "period_start": 0, "period_days": 30})
        assert r.status_code == 400
        r = await client.put("/api/insights/consumption/allowances/instance/nope",
                             json={"allowance_executions": 10, "period_start": 0, "period_days": 30})
        assert r.status_code == 404
        r = await client.put("/api/insights/consumption/allowances/fleet/all",
                             json={"allowance_executions": 10, "period_start": 0, "period_days": 30,
                                   "baseline_successful": 5})
        assert r.status_code == 400
