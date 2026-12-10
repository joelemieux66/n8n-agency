"""n8n log-streaming ingest and the per-instance event source."""

import json

import pytest
import respx
from httpx import Response

from backend.config import add_instance, get_instance_by_id

N8N = "http://n8n.test:5678"
TOKEN = "push-token-abc"


def _event(name="n8n.workflow.success", eid="ev-1", **payload):
    base = {
        "executionId": "42",
        "workflowId": "wf1",
        "workflowName": "Daily",
        "projectId": "p1",
        "projectName": "FinTech",
    }
    base.update(payload)
    return {"id": eid, "eventName": name, "message": name, "ts": "2026-09-20T08:53:27.235-04:00", "payload": base}


@pytest.fixture()
def push_instance(tmp_data_dir):
    inst = add_instance(
        {"id": "inst-push", "name": "lab", "url": N8N, "api_key": "k", "event_source": "push", "events_token": TOKEN}
    )
    return inst if isinstance(inst, dict) and inst.get("id") else get_instance_by_id("inst-push")


@pytest.fixture()
def poll_instance(tmp_data_dir):
    add_instance({"id": "inst-poll", "name": "ce", "url": N8N, "api_key": "k"})
    return get_instance_by_id("inst-poll")


class TestIngest:
    async def test_unknown_instance_404(self, client):
        r = await client.post(
            "/api/n8n/events/ingest/nope", json=_event(), headers={"Authorization": f"Bearer {TOKEN}"}
        )
        assert r.status_code == 404

    async def test_poll_instance_404(self, client, poll_instance):
        r = await client.post(
            f"/api/n8n/events/ingest/{poll_instance['id']}", json=_event(), headers={"Authorization": f"Bearer {TOKEN}"}
        )
        assert r.status_code == 404

    async def test_bad_token_401(self, client, push_instance):
        r = await client.post(
            f"/api/n8n/events/ingest/{push_instance['id']}", json=_event(), headers={"Authorization": "Bearer wrong"}
        )
        assert r.status_code == 401
        r = await client.post(f"/api/n8n/events/ingest/{push_instance['id']}", json=_event())
        assert r.status_code == 401

    async def test_accepts_and_dedups(self, client, push_instance):
        h = {"Authorization": f"Bearer {TOKEN}"}
        url = f"/api/n8n/events/ingest/{push_instance['id']}"
        r = await client.post(url, json=_event(), headers=h)
        assert r.status_code == 202 and r.json() == {"accepted": 1, "duplicate": 0, "rejected": 0}
        r = await client.post(url, json=_event(), headers=h)
        assert r.json() == {"accepted": 0, "duplicate": 1, "rejected": 0}
        r = await client.post(url, json=[_event(eid="ev-2"), {"nope": 1}], headers=h)
        assert r.json() == {"accepted": 1, "duplicate": 0, "rejected": 1}
        listing = (await client.get("/api/n8n/events")).json()
        assert [e["event_id"] for e in listing["events"]] == ["ev-2", "ev-1"]
        assert listing["events"][0]["payload"]["workflowName"] == "Daily"

    async def test_malformed_body_is_not_an_error(self, client, push_instance):
        r = await client.post(
            f"/api/n8n/events/ingest/{push_instance['id']}",
            content=b"not json",
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        )
        assert r.status_code == 202 and r.json()["rejected"] == 1

    async def test_failure_lands_in_errors_feed(self, client, push_instance):
        h = {"Authorization": f"Bearer {TOKEN}"}
        ev = _event(
            "n8n.workflow.failed",
            eid="ev-f",
            success=False,
            lastNodeExecuted="One item per ticker",
            errorMessage="Invalid time value",
        )
        await client.post(f"/api/n8n/events/ingest/{push_instance['id']}", json=ev, headers=h)
        errors = (await client.get("/api/errors?instance_id=all")).json()["errors"]
        assert len(errors) == 1
        assert errors[0]["node_name"] == "One item per ticker"
        assert errors[0]["error_message"] == "Invalid time value"
        assert errors[0]["error_type"] == "WorkflowFailed"
        # a retry of the same execution does not duplicate the error
        ev2 = dict(ev, id="ev-f2")
        await client.post(f"/api/n8n/events/ingest/{push_instance['id']}", json=ev2, headers=h)
        assert len((await client.get("/api/errors?instance_id=all")).json()["errors"]) == 1

    async def test_filters(self, client, push_instance):
        h = {"Authorization": f"Bearer {TOKEN}"}
        url = f"/api/n8n/events/ingest/{push_instance['id']}"
        await client.post(
            url, json=[_event(eid="a"), _event("n8n.audit.user.login.success", eid="b", _email="x@y.z")], headers=h
        )
        audit_only = (await client.get("/api/n8n/events?prefix=n8n.audit")).json()["events"]
        assert [e["event_id"] for e in audit_only] == ["b"] and audit_only[0]["actor"] == "x@y.z"
        by_wf = (await client.get("/api/n8n/events?workflow_id=wf1&instance_id=inst-push")).json()["events"]
        assert len(by_wf) == 2
        s = (await client.get("/api/n8n/events/summary")).json()["instances"]
        assert s["inst-push"]["count_24h"] == 2 and s["inst-push"]["failed_24h"] == 0


class TestSource:
    @respx.mock
    async def test_get_source_probe(self, client, poll_instance):
        respx.get(f"{N8N}/api/v1/settings/log-streaming/event-types").mock(
            return_value=Response(403, json={"message": "no"})
        )
        r = await client.get(f"/api/n8n/events/instances/{poll_instance['id']}/source")
        assert r.status_code == 200
        d = r.json()
        assert d["event_source"] == "poll" and d["push_available"] is False and "licensed" in d["push_reason"]
        assert d["default_callback_url"].startswith("http://test")

    @respx.mock
    async def test_enable_push_registers_destination(self, client, poll_instance, monkeypatch):
        respx.get(f"{N8N}/api/v1/settings/log-streaming/event-types").mock(
            return_value=Response(200, json=["n8n.workflow.failed"])
        )
        created = respx.post(f"{N8N}/api/v1/settings/log-streaming/destinations").mock(
            return_value=Response(200, json={"id": "dest-1", "type": "webhook"})
        )
        r = await client.put(
            f"/api/n8n/events/instances/{poll_instance['id']}/source",
            json={
                "event_source": "push",
                "callback_url": "http://agd.local:3100/",
                "groups": ["n8n.workflow", "bogus"],
            },
        )
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["destination_id"] == "dest-1" and d["groups"] == ["n8n.workflow"]
        assert d["ingest_url"] == f"http://agd.local:3100/api/n8n/events/ingest/{poll_instance['id']}"
        sent = json.loads(created.calls[0].request.content)
        assert sent["url"] == d["ingest_url"] and sent["subscribedEvents"] == ["n8n.workflow"]
        bearer = sent["headerParameters"]["parameters"][0]["value"]
        assert bearer.startswith("Bearer ")
        inst = get_instance_by_id(poll_instance["id"])
        assert inst["event_source"] == "push" and inst["events_token"].startswith("$N8N_EVENTS")
        # the minted token authenticates the ingest route
        r = await client.post(
            f"/api/n8n/events/ingest/{poll_instance['id']}", json=_event(), headers={"Authorization": bearer}
        )
        assert r.status_code == 202 and r.json()["accepted"] == 1
        assert (await client.get("/api/n8n/instances")).json()["instances"][0]["event_source"] == "push"

    @respx.mock
    async def test_enable_push_refused_when_unlicensed_on_n8n(self, client, poll_instance, monkeypatch):
        respx.get(f"{N8N}/api/v1/settings/log-streaming/event-types").mock(return_value=Response(403, json={}))
        r = await client.put(
            f"/api/n8n/events/instances/{poll_instance['id']}/source",
            json={"event_source": "push", "callback_url": "http://agd.local"},
        )
        assert r.status_code == 409
        assert get_instance_by_id(poll_instance["id"]).get("event_source", "poll") == "poll"

    async def test_enable_push_refused_when_log_streaming_is_switched_off(self, client, poll_instance, push_instance):
        from backend import features

        features.set_state(override={"log_streaming": False})
        r = await client.put(
            f"/api/n8n/events/instances/{poll_instance['id']}/source",
            json={"event_source": "push", "callback_url": "http://agd.local"},
        )
        assert r.status_code == 404 and r.json()["detail"] == "feature_disabled"
        assert get_instance_by_id(poll_instance["id"]).get("event_source", "poll") == "poll"
        # An instance already on push keeps its ingest, and can still be moved back to poll.
        r = await client.post(
            f"/api/n8n/events/ingest/{push_instance['id']}", json=_event(), headers={"Authorization": f"Bearer {TOKEN}"}
        )
        assert r.status_code == 202
        r = await client.put(f"/api/n8n/events/instances/{push_instance['id']}/source", json={"event_source": "poll"})
        assert r.status_code == 200

    async def test_enable_push_needs_callback(self, client, poll_instance, monkeypatch):
        r = await client.put(f"/api/n8n/events/instances/{poll_instance['id']}/source", json={"event_source": "push"})
        assert r.status_code == 400

    @respx.mock
    async def test_disable_push_removes_destination(self, client, push_instance):
        from backend.config import update_instance

        update_instance(push_instance["id"], {"events_destination_id": "dest-9"})
        deleted = respx.delete(f"{N8N}/api/v1/settings/log-streaming/destinations/dest-9").mock(
            return_value=Response(200, json={})
        )
        r = await client.put(f"/api/n8n/events/instances/{push_instance['id']}/source", json={"event_source": "poll"})
        assert r.status_code == 200 and r.json() == {"event_source": "poll", "destination_removed": True}
        assert deleted.called
        inst = get_instance_by_id(push_instance["id"])
        assert inst["event_source"] == "poll" and inst["events_destination_id"] == ""
        r = await client.post(
            f"/api/n8n/events/ingest/{push_instance['id']}", json=_event(), headers={"Authorization": f"Bearer {TOKEN}"}
        )
        assert r.status_code == 404

    async def test_bad_source_value(self, client, poll_instance):
        r = await client.put(f"/api/n8n/events/instances/{poll_instance['id']}/source", json={"event_source": "magic"})
        assert r.status_code == 400


class TestRetention:
    async def test_prune_removes_only_old_rows(self, client, push_instance, monkeypatch):
        from backend.database import get_db
        from backend.modules.n8n_events import retention, store

        db = await get_db()
        await db.execute("DELETE FROM n8n_events")
        await db.commit()
        rows = [
            {"event_id": "old", "event_name": "n8n.workflow.success", "ts": "", "payload": {}},
            {"event_id": "new", "event_name": "n8n.workflow.success", "ts": "", "payload": {}},
        ]
        await store.insert_events(push_instance["id"], rows)
        await db.execute("UPDATE n8n_events SET received_at = agd_now('-40 days') WHERE event_id = 'old'")
        await db.commit()

        monkeypatch.setenv("AGD_N8N_EVENTS_RETENTION_DAYS", "0")
        assert await retention.prune_once() == 0

        monkeypatch.setenv("AGD_N8N_EVENTS_RETENTION_DAYS", "30")
        assert await retention.prune_once() == 1
        left = await store.list_events([push_instance["id"]], hours=0)
        assert [r["event_id"] for r in left] == ["new"]

        monkeypatch.setenv("AGD_N8N_EVENTS_RETENTION_DAYS", "junk")
        assert retention.retention_days() == 30

    async def test_loop_starts_and_stops(self, client):
        from backend.modules.n8n_events import retention

        retention.start()
        assert retention._task is not None and not retention._task.done()
        await retention.stop()
        assert retention._task is None
