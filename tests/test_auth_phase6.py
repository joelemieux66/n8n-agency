"""Login spec phase 6: hard tenancy.

Workspaces in Postgres under their org, `all` as the org's instances, the
instance path guard, per-org ingest tokens stamping `org_id` on errors,
messages and spans, org-held WebSocket events, and the single-org and edge
installs keeping their fleet-wide behaviour.
"""

from __future__ import annotations

import json

import pytest

from backend import workspace_records
from backend.auth import bootstrap as auth_bootstrap
from backend.config import add_instance, load_config, save_config, settings
from tests import test_auth_phase1 as p1
from tests import test_auth_phase4 as p4
from tests import test_otel_receiver as otel

_client, _login = p1._client, p1._login
outbox, cloud_mode, cc = p4.outbox, p4.cloud_mode, p4.cc  # fixtures re-registered for this module
local_mode, c = p1.local_mode, p1.c
ALICE, BOB = p4.ALICE, p4.BOB
CAROL = {"email": "carol@example.com", "password": "staple battery horse correct", "display_name": "Carol"}


async def _org_of(client) -> dict:
    me = (await client.get("/api/auth/me")).json()
    return me["org"]


def _inst(iid: str, workspace_id: str) -> None:
    add_instance({"id": iid, "name": iid, "url": f"http://{iid}", "api_key": "k", "workspace_id": workspace_id})


# ── workspaces belong to an org ───────────────────────────────────────────────


async def test_each_org_has_its_own_workspaces(cc, outbox):
    await p4._signup_and_verify(cc, outbox, ALICE)
    alice_org = await _org_of(cc)
    ws = (await cc.get("/api/workspaces")).json()["workspaces"]
    assert [w["org_id"] for w in ws] == [alice_org["id"]] and ws[0]["name"] == "Default"
    assert "default" not in [w["id"] for w in ws]  # org default's workspace is not theirs
    r = await cc.post("/api/workspaces", json={"name": "Acme"})
    assert r.status_code == 200 and r.json()["workspace"]["id"] == "ws_acme"
    assert r.json()["workspace"]["org_id"] == alice_org["id"]

    async with _client() as bob:
        await p4._signup_and_verify(bob, outbox, BOB)
        bob_org = await _org_of(bob)
        ws = (await bob.get("/api/workspaces")).json()["workspaces"]
        assert len(ws) == 1 and ws[0]["org_id"] == bob_org["id"] and ws[0]["id"] != "default"
        # Another org's workspace is unknown to Bob: as a scope, to edit, to remove, and as a project mapping.
        assert (await bob.get("/api/workspaces", headers={"X-AGD-Workspace": "ws_acme"})).status_code == 400
        assert (await bob.put("/api/workspaces/ws_acme", json={"name": "Mine"})).status_code == 400
        assert (await bob.delete("/api/workspaces/ws_acme")).status_code == 400
        assert (await bob.get("/api/workspaces/ws_acme/projects")).status_code == 404
        r = await bob.post("/api/workspaces", json={"name": "Acme"})
        assert r.json()["workspace"]["id"] == "ws_acme_2"  # ids are global, names are not
        # An org keeps at least one workspace.
        assert (await bob.delete("/api/workspaces/ws_acme_2")).status_code == 200
        r = await bob.delete(f"/api/workspaces/{ws[0]['id']}")
        assert r.status_code == 400 and "at least one" in r.json()["detail"]
    # Alice still sees hers.
    assert [w["id"] for w in (await cc.get("/api/workspaces")).json()["workspaces"]][1] == "ws_acme"


async def test_instances_errors_and_moves_stay_inside_the_org(cc, outbox, test_db):
    from backend.modules.errors import collector

    await p4._signup_and_verify(cc, outbox, ALICE)
    alice_org = await _org_of(cc)
    alice_ws = (await cc.get("/api/workspaces")).json()["workspaces"][0]["id"]
    async with _client() as bob:
        await p4._signup_and_verify(bob, outbox, BOB)
        bob_org = await _org_of(bob)
        bob_ws = (await bob.get("/api/workspaces")).json()["workspaces"][0]["id"]
        _inst("n8n-a", alice_ws)
        _inst("n8n-b", bob_ws)
        for iid, org, msg in (("n8n-a", alice_org["id"], "alice boom"), ("n8n-b", bob_org["id"], "bob boom"),
                              ("", bob_org["id"], "bob unattributed")):
            await collector.store_error({"workflow_id": "wf", "error_message": msg, "instance_id": iid, "org_id": org})

        assert [i["id"] for i in (await cc.get("/api/n8n/instances")).json()["instances"]] == ["n8n-a"]
        assert [i["id"] for i in (await bob.get("/api/n8n/instances")).json()["instances"]] == ["n8n-b"]
        # `all` is the org: Alice sees her row; Bob sees his and the org's unattributed one.
        a = (await cc.get("/api/errors?instance_id=all")).json()
        assert [e["error_message"] for e in a["errors"]] == ["alice boom"] and a["count_24h"] == 1
        b = (await bob.get("/api/errors?instance_id=all")).json()
        assert sorted(e["error_message"] for e in b["errors"]) == ["bob boom", "bob unattributed"]
        # A workspace view of the same org hides the unattributed row.
        b = (await bob.get("/api/errors?instance_id=all", headers={"X-AGD-Workspace": bob_ws})).json()
        assert [e["error_message"] for e in b["errors"]] == ["bob boom"]
        # Another org's instance id is a 404 wherever it appears in a path, and an explicit scope.
        assert (await cc.get("/api/n8n/instances/n8n-b/topology")).status_code == 404
        assert (await cc.get("/api/errors?instance_id=n8n-b")).status_code == 404
        # Moves: neither end may be another org's.
        r = await cc.put("/api/n8n/instances/n8n-a/workspace", json={"workspace_id": bob_ws})
        assert r.status_code == 400
        r = await cc.put("/api/n8n/instances/n8n-b/workspace", json={"workspace_id": alice_ws})
        assert r.status_code == 404
        # A key may only be held to one of the org's own workspaces.
        r = await cc.post(f"/api/orgs/{alice_org['id']}/api-keys", json={"name": "k", "workspace_id": bob_ws})
        assert r.status_code == 400 and r.json()["detail"] == "workspace_not_in_org"
        r = await cc.post(f"/api/orgs/{alice_org['id']}/api-keys", json={"name": "k", "workspace_id": alice_ws})
        assert r.status_code == 200
        headers = {"X-API-Key": r.json()["key"]}
        bob_key = await bob.post(f"/api/orgs/{bob_org['id']}/api-keys", json={"name": "bob", "workspace_id": bob_ws})
        bob_headers = {"X-API-Key": bob_key.json()["key"]}
        async with _client() as machine:
            for hdr, expected in ((headers, "n8n-a"), (bob_headers, "n8n-b")):
                listed = await machine.get("/api/v1/n8n/instances", headers=hdr)
                assert [i["id"] for i in listed.json()["instances"]] == [expected]
            foreign = {**bob_headers, "X-AGD-Instance": "n8n-a"}
            assert (await machine.get("/api/v1/n8n/workflows", headers=foreign)).status_code == 404
            assert (await machine.get("/api/v1/n8n/workflows", headers=bob_headers)).status_code == 404
            own = await machine.get("/api/v1/errors", headers={**bob_headers, "X-AGD-Instance": "n8n-b"})
            assert [row["error_message"] for row in own.json()["errors"]] == ["bob boom"]
            assert (await machine.get("/api/v1/agents", headers=bob_headers)).status_code == 403
        # The cookie identity cannot add authority to the API key.
        assert (await cc.get("/api/v1/n8n/workflows", headers=foreign)).status_code == 404
        # The install default is Alice's instance. Bob's requests resolve to his own, never to it.
        assert (await bob.get("/api/n8n/instances")).json()["active_id"] == "n8n-b"
        # A scope with no instance has no authorized active target.
        # Neither an empty selection nor an empty list means fleet-wide delete.
        empty = (await bob.post("/api/workspaces", json={"name": "Empty"})).json()["workspace"]["id"]
        scoped = {"X-AGD-Workspace": empty}
        assert (await bob.get("/api/n8n/instances", headers=scoped)).json()["active_id"] == ""
        r = await bob.post("/api/errors/clear-group", json={"workflow_id": "wf"}, headers=scoped)
        assert r.status_code == 404
        assert (await bob.delete("/api/errors/single", headers=scoped)).status_code == 404
        removed = await bob.delete("/api/errors", params={"workspace": empty, "instance_id": "all"})
        assert removed.json()["deleted"] == 0
        removed = await bob.delete("/api/errors", params={"instance_id": "all"})
        assert removed.json()["deleted"] == 2
        assert (await cc.get("/api/errors")).json()["errors"][0]["error_message"] == "alice boom"
    # The audit line names the org.
    from backend import audit

    assert audit.org() in ("", alice_org["id"], bob_org["id"])


async def test_member_sees_only_the_workspaces_on_their_membership(cc, outbox, monkeypatch):
    await p4._signup_and_verify(cc, outbox, ALICE)
    org = await _org_of(cc)
    home = (await cc.get("/api/workspaces")).json()["workspaces"][0]["id"]
    acme = (await cc.post("/api/workspaces", json={"name": "Acme"})).json()["workspace"]["id"]
    r = await cc.post(f"/api/orgs/{org['id']}/invites",
                      json={"email": CAROL["email"], "org_role": "member", "workspace_roles": {acme: "viewer"}})
    assert r.json()["link"] is None
    token = outbox[-1][2].split("invite=")[1].split()[0]
    async with _client() as carol:
        r = await carol.post("/api/auth/invites/accept", json={"token": token, "password": CAROL["password"],
                                                              "display_name": "Carol"})
        assert r.status_code == 200, r.text
        assert [w["id"] for w in (await carol.get("/api/workspaces")).json()["workspaces"]] == [acme]
        from unittest.mock import AsyncMock

        from backend.config import get_active_instance_id
        from backend.modules.n8n_proxy import client as upstream

        targets: list[str] = []

        async def _read(*args, **kwargs):
            targets.append(get_active_instance_id())
            return {"workflows": []}

        read = AsyncMock(side_effect=_read)
        delete = AsyncMock()
        monkeypatch.setattr(upstream, "list_workflows", read)
        monkeypatch.setattr(upstream, "delete_workflow", delete)
        # The install default is an instance Carol cannot see, and she can see no other: no target.
        _inst("unassigned", home)
        assert (await carol.get("/api/n8n/instances")).json()["active_id"] == ""
        assert (await carol.get("/api/n8n/workflows")).status_code == 404
        read.assert_not_awaited()
        # With one she can see, her requests fall back to it and never to the default.
        _inst("assigned", acme)
        listed = (await carol.get("/api/n8n/instances")).json()
        assert [i["id"] for i in listed["instances"]] == ["assigned"]
        assert listed["active_id"] == "assigned" and listed["default_id"] == ""
        assert (await carol.get("/api/n8n/workflows")).status_code == 200
        assert (await carol.post("/api/n8n/instances/unassigned/activate")).status_code == 404
        assert (await carol.post("/api/n8n/instances/assigned/activate")).status_code == 200
        assert (await carol.get("/api/n8n/workflows")).status_code == 200
        assert targets == ["assigned", "assigned"]
        assert (await carol.delete("/api/n8n/workflows/sample")).status_code == 403
        delete.assert_not_awaited()
        assert (await carol.delete("/api/errors")).status_code == 403
        # Selecting a target changes only Carol's session view.
        assert (await cc.get("/api/status")).json()["active_instance"]["id"] == "unassigned"
        # The home workspace exists but Carol holds no role there, so it is unknown as a scope.
        assert (await carol.get("/api/n8n/instances", headers={"X-AGD-Workspace": home})).status_code == 400
        assert (await cc.get("/api/n8n/instances", headers={"X-AGD-Workspace": home})).status_code == 200


# ── per-org ingest tokens ─────────────────────────────────────────────────────


async def test_ingest_tokens_attribute_rows_to_the_org(cc, outbox, test_db, monkeypatch):
    monkeypatch.setattr(settings, "agd_webhook_token", "")
    await p4._signup_and_verify(cc, outbox, ALICE)
    async with _client() as bob, _client() as machine:
        await p4._signup_and_verify(bob, outbox, BOB)
        bob_org = await _org_of(bob)
        # Cloud mode: no token, no ingest.
        assert (await machine.post("/api/errors/webhook", json={"error_message": "x"})).status_code == 401
        r = await bob.post(f"/api/orgs/{bob_org['id']}/ingest-tokens", json={"name": "handler", "kind": "webhook"})
        assert r.status_code == 200, r.text
        tok = r.json()["token"]
        assert tok.startswith("agdi_webhook_") and r.json()["header"] == "x-agd-webhook-token"
        listed = (await bob.get(f"/api/orgs/{bob_org['id']}/ingest-tokens")).json()["ingest_tokens"]
        assert len(listed) == 1 and listed[0]["token_prefix"] == tok[:16] and "token" not in listed[0]
        assert (await bob.post(f"/api/orgs/{bob_org['id']}/ingest-tokens", json={"name": "x", "kind": "nope"})
                ).status_code == 400

        hdr = {"X-AGD-Webhook-Token": tok}
        r = await machine.post("/api/errors/webhook", json={"workflow_id": "wf", "error_message": "hook"},
                               headers=hdr)
        assert r.status_code == 200, r.text
        rows = await test_db.fetch("SELECT org_id, instance_id FROM errors")
        assert [dict(x) for x in rows] == [{"org_id": bob_org["id"], "instance_id": ""}]
        r = await machine.post("/api/messages/webhook", json={"title": "hi"},
                               headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 200
        # Bob's org sees them; Alice's does not.
        assert [e["error_message"] for e in (await bob.get("/api/errors?instance_id=all")).json()["errors"]] == ["hook"]
        assert (await cc.get("/api/errors?instance_id=all")).json()["errors"] == []
        assert [m["title"] for m in (await bob.get("/api/messages")).json()["messages"]] == ["hi"]
        assert (await cc.get("/api/messages")).json()["messages"] == []
        # A webhook token is not an OTel token; a disabled token is refused; wrong kind of header too.
        monkeypatch.setattr(settings, "agd_otel_enabled", True)
        monkeypatch.setattr(settings, "agd_otel_token", "")
        assert (await otel._post(machine, headers={"X-AGD-OTel-Token": tok})).status_code == 401
        r = await machine.post("/api/errors/webhook", json={}, headers={"X-AGD-Webhook-Token": "agdi_webhook_nope"})
        assert r.status_code == 401
        r = await bob.delete(f"/api/orgs/{bob_org['id']}/ingest-tokens/{listed[0]['id']}")
        assert r.status_code == 200
        assert (await machine.post("/api/errors/webhook", json={}, headers=hdr)).status_code == 401
        # The install-wide token still works and means org default.
        monkeypatch.setattr(settings, "agd_webhook_token", "hook-env")
        r = await machine.post("/api/messages/webhook", json={"title": "env"},
                               headers={"X-AGD-Webhook-Token": "hook-env"})
        assert r.status_code == 200
        rows = await test_db.fetch("SELECT org_id FROM messages WHERE title = 'env'")
        assert rows[0]["org_id"] == "default"


async def test_otel_token_stamps_the_org_on_spans(cc, outbox, test_db, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    await p4._signup_and_verify(cc, outbox, ALICE)
    org = await _org_of(cc)
    r = await cc.post(f"/api/orgs/{org['id']}/ingest-tokens", json={"name": "n8n export", "kind": "otel"})
    tok = r.json()["token"]
    async with _client() as machine:
        assert (await otel._post(machine)).status_code == 401
        assert (await otel._post(machine, headers={"X-AGD-OTel-Token": tok})).status_code == 200
    rows = await test_db.fetch("SELECT DISTINCT org_id FROM otel_spans")
    assert [x["org_id"] for x in rows] == [org["id"]]
    listed = (await cc.get(f"/api/orgs/{org['id']}/ingest-tokens")).json()["ingest_tokens"]
    assert listed[0]["last_used_at"]


# ── events stay inside the org ────────────────────────────────────────────────


async def test_websocket_events_carrying_an_org_reach_only_its_sessions(monkeypatch):
    from backend.websocket import ConnectionManager

    class Fake:
        def __init__(self):
            self.sent = []

        async def accept(self):
            pass

        async def send_text(self, text):
            self.sent.append(json.loads(text)["data"])

    m = ConnectionManager()
    a, b, edge = Fake(), Fake(), Fake()
    async def live_session(ws):
        return {"org_id": "o_a" if ws is a else "o_b", "membership": {"org_role": "owner"}}

    monkeypatch.setattr(m, "session_context", live_session)
    await m.connect(a, org_id="o_a")
    await m.connect(b, org_id="o_b")
    await m.connect(edge)
    await m.broadcast("error", {"id": 1, "org_id": "o_a"})
    await m.broadcast("status", {"ok": True})
    assert [d["id"] for d in a.sent if "id" in d] == [1] and all("id" not in d for d in b.sent)
    assert len(edge.sent) == 2 and len(a.sent) == 1 and len(b.sent) == 0


# ── single-org and edge installs keep their fleet-wide behaviour ──────────────


async def test_local_single_org_stays_fleet_wide_and_imports_the_file(c, test_db, tmp_data_dir):
    cfg = load_config()  # the fixture already booted once; an install upgrading from the file has no flag yet
    cfg.pop("workspaces_imported", None)
    cfg["workspaces"] = [{"id": "ws_legacy", "name": "Legacy", "color": "#123",
                          "projects": {"i1": {"id": "7", "name": "P"}}}]
    save_config(cfg)
    first = await auth_bootstrap.bootstrap(test_db)
    assert first["workspaces"] == {"imported": 1, "orgs": 0}
    assert (await auth_bootstrap.bootstrap(test_db))["workspaces"] == {"imported": 0, "orgs": 0}
    assert load_config()["workspaces_imported"] is True
    from backend.config import get_workspace, workspace_project

    assert get_workspace("ws_legacy")["org_id"] == "default" and workspace_project("ws_legacy", "i1")["id"] == "7"

    await p1._setup_owner(c)
    _inst("n8n-1", "ws_legacy")
    _inst("n8n-2", "ws_gone")  # unknown workspace reads as default
    ws = (await c.get("/api/workspaces")).json()["workspaces"]
    assert [w["id"] for w in ws] == ["default", "ws_legacy"] and ws[0]["org_id"] == "default"
    # One org owns every workspace, so `all` is fleet-wide (None), exactly as before.
    from backend.workspaces import scope_filter, set_org

    set_org("default")
    assert scope_filter("all") is None
    assert [i["id"] for i in (await c.get("/api/n8n/instances")).json()["instances"]] == ["n8n-1", "n8n-2"]
    r = await c.post("/api/workspaces", json={"name": "Ops"})
    assert r.status_code == 200 and r.json()["workspace"]["org_id"] == "default"
    # A second org appears: now the default org's view narrows to its own workspaces.
    await _org(test_db, "o_other")
    await workspace_records.create(test_db, org_id="o_other", name="Theirs", workspace_id="ws_theirs")
    _inst("n8n-3", "ws_theirs")
    assert [i["id"] for i in (await c.get("/api/n8n/instances")).json()["instances"]] == ["n8n-1", "n8n-2"]


async def test_edge_mode_is_unchanged(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_webhook_token", "")
    monkeypatch.setattr(settings, "agd_open_ingest", True)
    r = await client.post("/api/workspaces", json={"name": "Acme"})
    ws = r.json()["workspace"]
    assert r.status_code == 200 and ws == {"id": "ws_acme", "org_id": "default", "name": "Acme", "color": "",
                                           "created_at": ws["created_at"], "instance_count": 0}
    assert [w["id"] for w in (await client.get("/api/workspaces")).json()["workspaces"]] == ["default", "ws_acme"]
    # Open ingest (AGD_OPEN_INGEST) lands in org default.
    assert (await client.post("/api/messages/webhook", json={"title": "lan"})).status_code == 200
    assert (await client.get("/api/messages")).json()["messages"][0]["org_id"] == "default"


async def _org(db, org_id: str) -> None:
    """A bare org row: workspaces.org_id references orgs(id) since migration 032."""
    await db.execute("INSERT INTO orgs (id, slug, name, plan) VALUES (?, ?, ?, 'license')", (org_id, org_id, org_id))


@pytest.mark.parametrize("ws_id", ["default", "ws_acme"])
async def test_workspace_visibility_is_unrestricted_without_a_session(test_db, ws_id):
    from backend.workspaces import set_org, workspace_visible

    await _org(test_db, "o_x")
    await workspace_records.create(test_db, org_id="o_x", name="Acme")
    set_org(None)
    assert workspace_visible(ws_id)
    set_org("o_x")
    assert workspace_visible(ws_id) == (ws_id == "ws_acme")
