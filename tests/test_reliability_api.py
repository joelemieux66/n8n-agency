"""Reliability: rollups from events, the scan, findings, dismissals and the API."""

import time
from datetime import date, datetime, timedelta, timezone

import pytest
import respx
from httpx import Response

from backend.config import add_instance, get_instance_by_id
from backend.modules.reliability import constants as C
from backend.modules.reliability import rollup, store
from backend.modules.reliability.series import day_number, today_utc_day

N8N = "http://n8n.test:5678"
TOKEN = "push-token-abc"


@pytest.fixture()
def push_instance(tmp_data_dir):
    add_instance({"id": "inst-push", "name": "lab", "url": N8N, "api_key": "k", "event_source": "push",
                  "events_token": TOKEN})
    return get_instance_by_id("inst-push")


def _n8n_mocks(active=True, workflows=None):
    wfs = workflows if workflows is not None else [{"id": "wf1", "name": "Daily", "active": active},
                                                   {"id": "steady", "name": "Steady", "active": True}]
    respx.get(f"{N8N}/api/v1/workflows").mock(return_value=Response(200, json={"data": wfs, "nextCursor": None}))
    respx.get(f"{N8N}/api/v1/executions").mock(return_value=Response(200, json={"data": [], "nextCursor": None}))


async def _seed(instance_id, runs=120, failures=2, days=C.WINDOW_DAYS, quiet_last=0, workflow="wf1"):
    """One workflow under test plus a steady neighbour, so the source itself never looks collapsed."""
    today = date.today()
    rollups, coverage = [], []
    for back in range(1, days + 1):
        d = today - timedelta(days=back)
        r = 0 if back <= quiet_last else runs
        f = 0 if back <= quiet_last else failures
        rollups.append({"instance_id": instance_id, "workflow_id": workflow, "utc_day": d, "runs": r,
                        "successes": r - f, "failures": f, "workflow_name": "Daily"})
        rollups.append({"instance_id": instance_id, "workflow_id": "steady", "utc_day": d, "runs": 300,
                        "successes": 299, "failures": 1, "workflow_name": "Steady"})
        coverage.append({"instance_id": instance_id, "utc_day": d, "events_received": r + 300,
                         "counted_runs": r + 300})
    await store.upsert_rollups(rollups)
    await store.upsert_coverage(coverage)


class TestRollup:
    async def test_events_become_rollups_and_coverage(self, client, push_instance):
        h = {"Authorization": f"Bearer {TOKEN}"}
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

        def ev(eid, name, mode="trigger", wf="wf1"):
            return {"id": eid, "eventName": name, "ts": ts,
                    "payload": {"executionId": eid, "workflowId": wf, "workflowName": "Daily", "mode": mode}}

        await client.post(f"/api/n8n/events/ingest/{push_instance['id']}", headers=h, json=[
            ev("1", "n8n.workflow.success"), ev("2", "n8n.workflow.success"), ev("3", "n8n.workflow.failed"),
            ev("4", "n8n.workflow.success", mode="manual"), ev("5", "n8n.workflow.success", mode="integrated"),
            ev("6", "n8n.workflow.started"),
        ])
        res = await rollup.rebuild_from_events()
        assert res == {"rollups": 1, "coverage": 1}
        series, names = await store.load_series(push_instance["id"], today_utc_day() - 1, today_utc_day())
        p = series["wf1"][0]
        assert (p.runs, p.failures, p.sub_runs) == (3, 1, 1) and names["wf1"] == "Daily"
        assert today_utc_day() in await store.coverage_days(push_instance["id"])


class TestScan:
    @respx.mock
    async def test_scan_finds_a_drop_then_clears_it_when_the_workflow_is_gone(self, client, push_instance):
        _n8n_mocks()
        await _seed(push_instance["id"], quiet_last=1)
        r = await client.post("/api/reliability/scan?wait=true")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "succeeded" and body["findings"] == 1 and body["opened"] == 1
        q = (await client.get("/api/reliability/findings?tab=changed")).json()["findings"]
        assert len(q) == 1 and q[0]["kind"] == "volume_drop" and q[0]["severity"] == "high"
        assert q[0]["label"] == "Stopped running" and q[0]["instance_name"] == "lab"
        s = (await client.get("/api/reliability/summary")).json()
        assert s["open"]["high"] == 1 and s["last_scan"]["status"] == "succeeded"
        # a second scan re-stores the same episode: nothing new opens, nothing clears
        body = (await client.post("/api/reliability/scan?wait=true")).json()
        assert body["opened"] == 0 and body["cleared"] == 0
        # the workflow's history disappears from the window: the set difference clears it
        db = await store.get_db()
        await db.execute("DELETE FROM reliability_daily_rollup WHERE workflow_id = 'wf1'")
        await db.commit()
        body = (await client.post("/api/reliability/scan?wait=true")).json()
        assert body["cleared"] == 1
        assert (await client.get("/api/reliability/findings?tab=changed")).json()["findings"] == []

    @respx.mock
    async def test_deactivated_workflow_is_never_a_drop(self, client, push_instance):
        _n8n_mocks(active=False)
        await _seed(push_instance["id"], quiet_last=1)
        body = (await client.post("/api/reliability/scan?wait=true")).json()
        assert body["findings"] == 0

    @respx.mock
    async def test_thin_history_is_held_not_cleared(self, client, push_instance):
        _n8n_mocks()
        await _seed(push_instance["id"], quiet_last=1)
        await client.post("/api/reliability/scan?wait=true")
        db = await store.get_db()
        await db.execute("DELETE FROM reliability_daily_coverage WHERE utc_day < CURRENT_DATE - 10")
        await db.commit()
        body = (await client.post("/api/reliability/scan?wait=true")).json()
        assert body["cleared"] == 0 and body["held"] and body["held"][0]["kinds"] == "baseline"
        assert len((await client.get("/api/reliability/findings?tab=changed")).json()["findings"]) == 1

    @respx.mock
    async def test_a_failing_instance_is_skipped_and_the_rest_is_scanned(self, client, push_instance):
        _n8n_mocks()
        await _seed(push_instance["id"], quiet_last=1)
        await client.post("/api/reliability/scan?wait=true")
        add_instance({"id": "inst-broken", "name": "broken", "url": "http://broken.test", "api_key": "k"})
        respx.get("http://broken.test/api/v1/executions").mock(return_value=Response(500))
        body = (await client.post("/api/reliability/scan?wait=true")).json()
        assert body["status"] == "succeeded"
        assert [u["instance_id"] for u in body["unreachable"]] == ["inst-broken"]
        assert body["instances"] == 1 and body["cleared"] == 0
        assert len((await client.get("/api/reliability/findings?tab=changed")).json()["findings"]) == 1

    @respx.mock
    async def test_an_unreachable_instance_keeps_its_findings(self, client, push_instance):
        wfs = [{"id": "wf1", "name": "Daily", "active": True}, {"id": "steady", "name": "Steady", "active": True}]
        respx.get(f"{N8N}/api/v1/workflows").mock(return_value=Response(200, json={"data": wfs, "nextCursor": None}))
        broken = {"on": False}
        respx.get(f"{N8N}/api/v1/executions").mock(side_effect=lambda req: Response(500) if broken["on"] else
                                                   Response(200, json={"data": [], "nextCursor": None}))
        await _seed(push_instance["id"], quiet_last=1)
        await client.post("/api/reliability/scan?wait=true")
        assert len((await client.get("/api/reliability/findings?tab=changed")).json()["findings"]) == 1
        from backend.config import update_instance
        update_instance(push_instance["id"], {"event_source": "poll"})  # now it must be read...
        broken["on"] = True                                               # ...and it cannot be
        body = (await client.post("/api/reliability/scan?wait=true")).json()
        assert body["status"] == "succeeded" and body["unreachable"] and body["cleared"] == 0
        assert len((await client.get("/api/reliability/findings?tab=changed")).json()["findings"]) == 1

    @respx.mock
    async def test_an_unreadable_workflow_list_keeps_volume_drop_findings(self, client, push_instance):
        wfs = [{"id": "wf1", "name": "Daily", "active": True}, {"id": "steady", "name": "Steady", "active": True}]
        broken = {"on": False}
        respx.get(f"{N8N}/api/v1/workflows").mock(side_effect=lambda req: Response(500) if broken["on"] else
                                                  Response(200, json={"data": wfs, "nextCursor": None}))
        respx.get(f"{N8N}/api/v1/executions").mock(return_value=Response(200, json={"data": [], "nextCursor": None}))
        await _seed(push_instance["id"], quiet_last=1)
        await client.post("/api/reliability/scan?wait=true")
        assert len((await client.get("/api/reliability/findings?tab=changed")).json()["findings"]) == 1
        broken["on"] = True
        body = (await client.post("/api/reliability/scan?wait=true")).json()
        assert body["status"] == "succeeded" and body["cleared"] == 0
        assert len((await client.get("/api/reliability/findings?tab=changed")).json()["findings"]) == 1

    @respx.mock
    async def test_a_storage_error_fails_the_scan_instead_of_skipping_the_instance(self, client, push_instance,
                                                                                    monkeypatch):
        _n8n_mocks()
        await _seed(push_instance["id"], quiet_last=1)
        await client.post("/api/reliability/scan?wait=true")

        async def boom(*a, **kw):
            raise RuntimeError("database went away")

        monkeypatch.setattr(store, "has_coverage", boom)
        body = (await client.post("/api/reliability/scan?wait=true")).json()
        assert body["status"] == "failed" and "database went away" in body["error"]
        assert body["unreachable"] == [] and body["cleared"] == 0
        assert len((await client.get("/api/reliability/findings?tab=changed")).json()["findings"]) == 1

    @respx.mock
    async def test_chronic_snooze_needs_reason_and_days_and_expires_at_midnight(self, client, push_instance):
        _n8n_mocks()
        await _seed(push_instance["id"], runs=100, failures=30)
        await client.post("/api/reliability/scan?wait=true")
        chronic = (await client.get("/api/reliability/findings?tab=chronic")).json()["findings"]
        assert len(chronic) == 1 and chronic[0]["kind"] == "chronic_failures"
        fid = chronic[0]["id"]
        r = await client.post(f"/api/reliability/findings/{fid}/dismiss", json={"reason": "expected"})
        assert r.status_code == 400
        assert (await client.post(f"/api/reliability/findings/{fid}/dismiss",
                                  json={"reason": "whatever", "days": 3})).status_code == 400
        r = await client.post(f"/api/reliability/findings/{fid}/dismiss", json={"reason": "fix_planned", "days": 3})
        assert r.status_code == 200
        exp = datetime.fromtimestamp(r.json()["expires_at"], tz=timezone.utc)
        assert (exp.hour, exp.minute) == (0, 0) and exp.date() == date.today() + timedelta(days=3)
        assert (await client.get("/api/reliability/findings?tab=chronic")).json()["findings"] == []
        dismissed = (await client.get("/api/reliability/findings?tab=dismissed")).json()["findings"]
        assert dismissed[0]["dismissed"] is True and dismissed[0]["dismiss_reason"] == "fix_planned"
        # the snooze survives a scan
        await client.post("/api/reliability/scan?wait=true")
        assert (await client.get("/api/reliability/findings?tab=chronic")).json()["findings"] == []
        # undo needs no finding and reveals it again
        assert (await client.delete(f"/api/reliability/findings/{fid}/dismiss")).json()["removed"] is True
        assert len((await client.get("/api/reliability/findings?tab=chronic")).json()["findings"]) == 1

    @respx.mock
    async def test_activity_and_scope(self, client, push_instance):
        _n8n_mocks()
        await _seed(push_instance["id"], days=10)
        r = await client.get(f"/api/reliability/workflows/{push_instance['id']}/wf1/activity?weeks=2")
        assert r.status_code == 200 and len(r.json()["days"]) == 10 and r.json()["covered_days"] == 10
        r = await client.get("/api/reliability/findings?kind=nope")
        assert r.status_code == 400

    async def test_scan_conflict(self, client, push_instance):
        await store.start_scan("manual", int(time.time()))
        r = await client.post("/api/reliability/scan?wait=true")
        assert r.status_code == 409

    @respx.mock
    async def test_poll_instance_is_backfilled_from_executions(self, client, tmp_data_dir):
        add_instance({"id": "inst-poll", "name": "ce", "url": N8N, "api_key": "k"})
        respx.get(f"{N8N}/api/v1/workflows").mock(return_value=Response(200, json={"data": [], "nextCursor": None}))
        # Noon, so `hours=1` back stays on the same UTC day at any time of day.
        now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
        items = []
        for back in range(1, 40):
            for i in range(3):
                items.append({"id": f"{back}-{i}", "status": "success" if i else "error", "mode": "trigger",
                              "workflowId": "wfp", "workflowData": {"name": "Poller"},
                              "startedAt": (now - timedelta(days=back, hours=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")})
        respx.get(f"{N8N}/api/v1/executions").mock(return_value=Response(200, json={"data": items, "nextCursor": None}))
        body = (await client.post("/api/reliability/scan?wait=true")).json()
        assert body["status"] == "succeeded" and body["backfilled"]
        series, names = await store.load_series("inst-poll", today_utc_day() - C.WINDOW_DAYS, today_utc_day() - 1)
        assert len(series["wfp"]) == C.WINDOW_DAYS and series["wfp"][0].failures == 1 and names["wfp"] == "Poller"
        covered = await store.coverage_days("inst-poll")
        assert day_number(date.today() - timedelta(days=1)) in covered and len(covered) >= C.WINDOW_DAYS
