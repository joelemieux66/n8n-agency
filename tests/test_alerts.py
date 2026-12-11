"""Alert routing: recipients, signing, the outbox, delivery, failure incidents."""

import json
import sys
import time

import pytest
import respx
from httpx import Response

from backend.config import add_instance, get_instance_by_id
from backend.modules.alerts import constants as C
from backend.modules.alerts import delivery, incidents, render, routing, signing, store

ROUTER_MOD = sys.modules["backend.modules.alerts.router"]

N8N = "http://n8n.test:5678"
TOKEN = "push-token-abc"
SLACK_HOOK = "https://hooks.slack.test/services/T000/B000/xyz"


@pytest.fixture()
def admin(monkeypatch):
    import backend.roles

    monkeypatch.setattr(backend.roles, "_admin_token_ok", lambda request: True)


@pytest.fixture()
def push_instance(tmp_data_dir):
    add_instance({"id": "inst-push", "name": "lab", "url": N8N, "api_key": "k", "event_source": "push",
                  "events_token": TOKEN})
    return get_instance_by_id("inst-push")


def _event(name="n8n.workflow.failed", eid="ev-1", **payload):
    base = {"executionId": "42", "workflowId": "wf1", "workflowName": "Daily", "mode": "trigger",
            "lastNodeExecuted": "HTTP", "errorMessage": "boom"}
    base.update(payload)
    return {"id": eid, "eventName": name, "ts": "2026-09-28T08:00:00.000Z", "payload": base}


# ── pure routing ─────────────────────────────────────────────────────────────

ALERT = {"id": 1, "kind": "failure", "severity": "high", "instance_id": "i1", "workflow_id": "w1"}
DEST = {"d1": {"id": "d1", "type": "slack", "enabled": True}, "d2": {"id": "d2", "type": "webhook", "enabled": True}}
CATCH_ALL = {"id": 10, "destination_id": "d1", "scope_type": "fleet", "scope_id": "all", "scope_filter": "unowned",
             "kinds": "failure,finding", "min_severity": "low", "recoveries": True}


def test_owner_obligates_and_catch_all_stands_down():
    owners = [{"id": 5, "role": "primary", "slack_user_id": "U1", "created_at": 1}]
    rs = routing.recipients_for(ALERT, "opened", owners, [CATCH_ALL], DEST, {})
    assert [(r.kind, r.route, r.target) for r in rs] == [("owner", "owner", "U1")]


def test_unreachable_primary_is_passed_over_for_the_backup():
    owners = [{"id": 5, "role": "primary", "slack_user_id": "", "created_at": 1},
              {"id": 6, "role": "backup", "slack_user_id": "U2", "created_at": 2},
              {"id": 7, "role": "backup", "slack_user_id": "U3", "created_at": 3}]
    assert routing.obligated_owner(owners)["id"] == 6


def test_nobody_owns_it_so_the_catch_all_hears():
    rs = routing.recipients_for(ALERT, "opened", [], [CATCH_ALL], DEST, {})
    assert [(r.kind, r.key, r.route) for r in rs] == [("destination", "d1", "catch_all")]


def test_watch_scope_severity_and_recoveries():
    sub = {"id": 11, "destination_id": "d2", "scope_type": "instance", "scope_id": "i1", "kinds": "failure",
           "min_severity": "high", "recoveries": False}
    assert [r.key for r in routing.recipients_for(ALERT, "opened", [], [sub], DEST, {})] == ["d2"]
    assert routing.recipients_for(ALERT, "recovered", [], [sub], DEST, {}) == []
    assert routing.recipients_for({**ALERT, "severity": "low"}, "opened", [], [sub], DEST, {}) == []
    other = {**sub, "scope_id": "i2"}
    assert routing.recipients_for(ALERT, "opened", [], [other], DEST, {}) == []
    ws = {**sub, "scope_type": "workspace", "scope_id": "client-a"}
    assert [r.key for r in routing.recipients_for(ALERT, "opened", [], [ws], DEST, {"client-a": ["i1"]})] == ["d2"]


def test_one_recipient_reached_two_ways_gets_one_row_at_the_higher_route():
    sub = {"id": 11, "destination_id": "d1", "scope_type": "fleet", "scope_id": "all", "kinds": "",
           "min_severity": "low"}
    rs = routing.recipients_for(ALERT, "opened", [], [sub, CATCH_ALL], DEST, {})
    assert len(rs) == 1 and rs[0].route == "subscription"


def test_disabled_destination_hears_nothing():
    dests = {"d1": {"id": "d1", "type": "slack", "enabled": False}}
    assert routing.recipients_for(ALERT, "opened", [], [CATCH_ALL], dests, {}) == []


# ── signing ──────────────────────────────────────────────────────────────────

def test_standard_webhooks_signature_round_trips_and_rotation_signs_twice():
    secret = signing.new_secret()
    body = b'{"id":"agd_1"}'
    hdrs = signing.headers({"secret": secret}, "agd_1", body, now=1_700_000_000)
    assert hdrs["webhook-signature"].startswith("v1,")
    assert signing.verify(secret, hdrs, body, now=1_700_000_000)
    assert not signing.verify(secret, hdrs, b"tampered", now=1_700_000_000)
    assert not signing.verify(secret, hdrs, body, now=1_700_000_000 + C.WEBHOOK_TOLERANCE_SEC + 1)
    prev = signing.new_secret()
    cfg = {"secret": secret, "secret_previous": prev, "secret_previous_until": 1_700_000_000 + 10}
    two = signing.headers(cfg, "agd_1", body, now=1_700_000_000)
    assert len(two["webhook-signature"].split(" ")) == 2
    assert signing.verify(prev, two, body, now=1_700_000_000)
    one = signing.headers(cfg, "agd_1", body, now=1_700_000_000 + 11)
    assert len(one["webhook-signature"].split(" ")) == 1


# ── destinations, catch-all, outbox, delivery ────────────────────────────────

def test_workflow_link_is_the_path_route():
    alert = {"id": 7, "workflow_id": "wf/1 a", "instance_id": "i", "evidence": {"execution_id": "42"}}
    lk = render.links(alert, "https://agd.test/")
    # /workflows/<id> is what frontend/js/router.js writes for a selected workflow.
    assert lk["workflow"] == "https://agd.test/workflows/wf%2F1%20a"
    assert render.links(alert, "")["workflow"] is None


@pytest.fixture(autouse=True)
def _fake_hooks_resolve(request, monkeypatch):
    """The Slack hook host here is made up and does not resolve, so the egress checks pass it; the real check is
    exercised by test_slack_webhook_to_an_internal_address_is_refused."""
    if request.node.get_closest_marker("real_egress"):
        return
    monkeypatch.setattr(ROUTER_MOD, "_egress_ok", lambda url: None)
    monkeypatch.setattr(delivery, "_check_egress", lambda url: None)


@pytest.mark.real_egress
async def test_slack_webhook_to_an_internal_address_is_refused(client, admin):
    for url in ("https://169.254.169.254/latest/meta-data", "http://hooks.slack.com/services/x"):
        r = await client.post("/api/alerts/destinations", json={"type": "slack", "name": "x", "webhook_url": url})
        assert r.status_code in (400, 422), r.text
    d = await client.post("/api/alerts/destinations", json={"type": "discord", "name": "d", "channel": "c"})
    assert d.status_code == 200, d.text
    r = await client.put(f"/api/alerts/destinations/{d.json()['id']}",
                         json={"type": "discord", "name": "", "webhook_url": "https://169.254.169.254/x"})
    assert r.status_code == 422, r.text


async def _slack_dest(client, name="ops", url=SLACK_HOOK):
    r = await client.post("/api/alerts/destinations", json={"type": "slack", "name": name, "webhook_url": url})
    assert r.status_code == 200, r.text
    return r.json()


class TestDestinations:
    async def test_create_list_test_send_and_catch_all(self, client, admin):
        d = await _slack_dest(client)
        assert d["type"] == "slack" and d["has_webhook_url"] and d["host"] == "hooks.slack.test"
        listing = (await client.get("/api/alerts/destinations")).json()["destinations"]
        assert [x["id"] for x in listing] == [d["id"]] and listing[0]["on_catch_all"] is False
        with respx.mock:
            respx.post(SLACK_HOOK).mock(return_value=Response(200, text="ok"))
            r = await client.post(f"/api/alerts/destinations/{d['id']}/test")
            assert r.json() == {"test": {"sent": True, "error": None}}
            respx.post(SLACK_HOOK).mock(return_value=Response(403, text="no"))
            r = await client.post(f"/api/alerts/destinations/{d['id']}/test")
            assert r.json()["test"]["sent"] is False
        r = await client.put("/api/alerts/catch-all", json={"destination_ids": [d["id"]]})
        assert r.json() == {"destination_ids": [d["id"]], "on": True}
        assert (await client.get("/api/alerts/destinations")).json()["destinations"][0]["on_catch_all"] is True
        r = await client.put("/api/alerts/catch-all", json={"destination_ids": []})
        assert r.json()["on"] is False

    async def test_webhook_destination_secret_shown_once_and_rotates(self, client, admin, monkeypatch):
        monkeypatch.setattr(ROUTER_MOD, "_egress_ok", lambda url: None)
        r = await client.post("/api/alerts/destinations",
                              json={"type": "webhook", "name": "recv", "url": "https://receiver.test/alerts"})
        d = r.json()
        assert d["secret"].startswith("whsec_") and "secret" not in json.dumps(
            (await client.get("/api/alerts/destinations")).json())
        rot = (await client.post(f"/api/alerts/destinations/{d['id']}/rotate")).json()
        assert rot["secret"] != d["secret"] and rot["previous_valid_until"] > int(time.time())

    async def test_slack_needs_a_channel_or_a_webhook(self, client, admin):
        r = await client.post("/api/alerts/destinations", json={"type": "slack", "name": "x"})
        assert r.status_code == 400


class TestOutboxAndDelivery:
    async def test_idempotency_bucket_and_backoff_ladder(self, client, admin):
        d = await _slack_dest(client)
        await client.put("/api/alerts/catch-all", json={"destination_ids": [d["id"]]})
        at = (int(time.time()) // 900) * 900 + 10  # inside one 15-minute idempotency bucket
        alert, opened = await store.open_or_touch("system", "high", "sys|x", "", "", "", "Disk full", {}, at)
        assert opened
        first = await delivery.announce(alert, "opened", at)
        again = await delivery.announce(alert, "opened", at + 60)
        assert len(first) == 1 and again == []
        with respx.mock:
            route = respx.post(SLACK_HOOK).mock(return_value=Response(500, text="down"))
            res = await delivery.deliver_due(at)
            assert res["failed"] == 1 and route.called
            rows = await store.due_rows(at + C.DELIVERY_BACKOFF_SEC[0])
            assert len(rows) == 1 and rows[0]["attempts"] == 1 and rows[0]["state"] == "failed"
            assert rows[0]["not_before"] == at + C.DELIVERY_BACKOFF_SEC[0]
            # not due before its retry time
            assert await store.due_rows(at + 5) == []
            respx.post(SLACK_HOOK).mock(return_value=Response(200, text="ok"))
            res = await delivery.deliver_due(at + C.DELIVERY_BACKOFF_SEC[0])
            assert res["sent"] == 1
        log = (await client.get("/api/alerts/log?filter=sent")).json()
        assert log["total"] == 1 and log["alerts"][0]["sent_count"] == 1
        assert log["alerts"][0]["recipients"][0]["route"] == "catch_all"
        assert (await client.get("/api/alerts/log")).json()["total"] == 0  # nothing not sent

    async def test_gone_receiver_is_dead_at_once_and_switches_the_destination_off(self, client, admin):
        d = await _slack_dest(client)
        await client.put("/api/alerts/catch-all", json={"destination_ids": [d["id"]]})
        at = int(time.time())
        alert, _ = await store.open_or_touch("system", "high", "sys|gone", "", "", "", "Gone", {}, at)
        await delivery.announce(alert, "opened", at)
        with respx.mock:
            respx.post(SLACK_HOOK).mock(return_value=Response(410))
            res = await delivery.deliver_due(at)
        assert res["dead"] == 1
        dest = await store.get_destination(d["id"])
        assert dest["enabled"] is False and dest["last_delivery_state"] == "dead"
        log = (await client.get("/api/alerts/log?filter=not_sent")).json()
        assert log["alerts"][0]["recipients"][0]["deliveries"][0]["last_error"] == "receiver_gone"

    async def test_signed_webhook_delivery_verifies(self, client, admin, monkeypatch):
        monkeypatch.setattr(ROUTER_MOD, "_egress_ok", lambda url: None)
        monkeypatch.setattr(delivery, "_check_egress", lambda url: None)
        d = (await client.post("/api/alerts/destinations",
                               json={"type": "webhook", "name": "recv", "url": "https://receiver.test/alerts"})).json()
        await client.put("/api/alerts/catch-all", json={"destination_ids": [d["id"]]})
        at = int(time.time())
        alert, _ = await store.open_or_touch("failure", "high", "failure|i|w", "i", "w", "Daily", "Daily failing",
                                             {"execution_id": "42"}, at)
        await delivery.announce(alert, "opened", at)
        with respx.mock:
            route = respx.post("https://receiver.test/alerts").mock(return_value=Response(204))
            assert (await delivery.deliver_due(at))["sent"] == 1
        req = route.calls[0].request
        assert signing.verify(d["secret"], dict(req.headers), req.content)
        body = json.loads(req.content)
        assert body["type"] == "alert.opened" and body["alert"]["workflow"]["name"] == "Daily"
        assert body["id"] == req.headers["webhook-id"]
        assert set(body["links"]) == {"workflow", "instance", "execution", "acknowledge", "n8n"}


class TestFailureIncidents:
    async def test_lifecycle_from_ingest_to_slack(self, client, admin, push_instance):
        d = await _slack_dest(client)
        await client.put("/api/alerts/catch-all", json={"destination_ids": [d["id"]]})
        h = {"Authorization": f"Bearer {TOKEN}"}
        url = f"/api/n8n/events/ingest/{push_instance['id']}"
        # not opted in: no incident
        await client.post(url, json=_event(eid="e0"), headers=h)
        assert await store.list_open("failure") == []
        r = await client.put(f"/api/alerts/workflows/{push_instance['id']}/wf1/settings", json={"failure_alerts": True})
        assert r.status_code == 200
        await client.post(url, json=[_event(eid="e1"), _event(eid="e2", executionId="43")], headers=h)
        open_ = await store.list_open("failure")
        assert len(open_) == 1 and open_[0]["failure_count"] == 2 and open_[0]["last_notified_at"] is None
        at = int(open_[0]["opened_at"])
        # the group wait has not passed: nothing announced
        assert (await incidents.tick(at + 5))["opened"] == 0
        with respx.mock:
            route = respx.post(SLACK_HOOK).mock(return_value=Response(200, text="ok"))
            assert (await incidents.tick(at + C.FAILURE_GROUP_WAIT_SEC + 1))["opened"] == 1
            assert (await delivery.deliver_due(at + C.FAILURE_GROUP_WAIT_SEC + 1))["sent"] == 1
            sent = json.loads(route.calls[0].request.content)
            assert "2 failures" in sent["text"] and sent["blocks"]
            # a success, then thirty quiet minutes, recovers and announces it
            await client.post(url, json=_event("n8n.workflow.success", eid="e3", executionId="44"), headers=h)
            await store.update_alert(open_[0]["id"], last_success_at=at + 60, last_seen_at=at)
            res = await incidents.tick(at + C.FAILURE_CLOSE_AFTER_QUIET_SEC + 1)
            assert res["recovered"] == 1
            assert (await delivery.deliver_due(at + C.FAILURE_CLOSE_AFTER_QUIET_SEC + 1))["sent"] == 1
            assert "recovered" in json.loads(route.calls[1].request.content)["text"]
        assert await store.list_open("failure") == []
        # the next failure on the key is "failing again"
        await client.post(url, json=_event(eid="e4", executionId="45"), headers=h)
        again = await store.list_open("failure")
        assert again[0]["evidence"]["again"] is True

    async def test_acknowledge_and_snooze_hold_the_opening(self, client, admin, push_instance):
        h = {"Authorization": f"Bearer {TOKEN}"}
        await client.put(f"/api/alerts/workflows/{push_instance['id']}/wf1/settings", json={"failure_alerts": True})
        await client.post(f"/api/n8n/events/ingest/{push_instance['id']}", json=_event(eid="a1"), headers=h)
        alert = (await store.list_open("failure"))[0]
        r = await client.post(f"/api/alerts/{alert['id']}/snooze", json={"duration_sec": 86400})
        assert r.status_code == 200
        assert (await incidents.tick(int(alert["opened_at"]) + 60))["opened"] == 0
        r = await client.post(f"/api/alerts/{alert['id']}/acknowledge")
        assert r.json()["first"] is True
        assert (await client.post(f"/api/alerts/{alert['id']}/acknowledge")).json()["first"] is False
        r = await client.post(f"/api/alerts/{alert['id']}/snooze", json={"duration_sec": 5})
        assert r.status_code == 400
        opened = (await client.get(f"/api/alerts/workflows/{push_instance['id']}/wf1/open")).json()
        assert opened["alerts"][0]["state"] == "acknowledged"

    async def test_turning_off_closes_open_incidents(self, client, admin, push_instance):
        h = {"Authorization": f"Bearer {TOKEN}"}
        await client.put(f"/api/alerts/workflows/{push_instance['id']}/wf1/settings", json={"failure_alerts": True})
        await client.post(f"/api/n8n/events/ingest/{push_instance['id']}", json=_event(eid="b1"), headers=h)
        r = await client.put(f"/api/alerts/workflows/{push_instance['id']}/wf1/settings",
                             json={"failure_alerts": False})
        assert r.json()["closed"] == 1
        closed = await store.list_for_workflow(push_instance["id"], "wf1", include_closed=True)
        assert closed[0]["close_reason"] == "disabled"

    async def test_owner_with_slack_id_is_reached_instead_of_the_catch_all(self, client, admin, push_instance,
                                                                             monkeypatch):
        monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
        d = await _slack_dest(client)
        await client.put("/api/alerts/catch-all", json={"destination_ids": [d["id"]]})
        r = await client.post(f"/api/alerts/workflows/{push_instance['id']}/wf1/owners",
                              json={"role": "primary", "name": "Frosty", "slack_user_id": "U123"})
        assert r.status_code == 200
        at = int(time.time())
        alert, _ = await store.open_or_touch("failure", "high", "failure|x", push_instance["id"], "wf1", "Daily",
                                             "Daily failing", {}, at)
        ids = await delivery.announce(alert, "opened", at)
        assert len(ids) == 1
        with respx.mock:
            route = respx.post("https://slack.com/api/chat.postMessage").mock(
                return_value=Response(200, json={"ok": True, "ts": "1", "channel": "D1"}))
            assert (await delivery.deliver_due(at))["sent"] == 1
        assert json.loads(route.calls[0].request.content)["channel"] == "U123"
        log = (await client.get("/api/alerts/log?filter=sent")).json()
        assert log["alerts"][0]["recipients"][0]["route"] == "owner"
