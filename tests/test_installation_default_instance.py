"""The installation default instance: an administrator sets it; a session's own switch never does."""

from __future__ import annotations

import logging

from backend import config
from backend.config import add_instance, settings
from tests import test_auth_phase1 as p1

local_mode, c, outbox = p1.local_mode, p1.c, p1.outbox  # fixtures re-registered for this module
_client = p1._client


def _inst(iid: str) -> None:
    add_instance({"id": iid, "name": iid, "url": f"http://{iid}.example", "api_key": "k", "workspace_id": "default"})


async def _member(owner, client, role: str = "operator") -> None:
    r = await owner.post("/api/orgs/default/invites", json={"email": "new@example.com", "org_role": "member",
                                                            "workspace_roles": {"*": role}})
    token = r.json()["link"].split("invite=", 1)[1]
    r = await client.post("/api/auth/invites/accept", json={"token": token, "password": "member passphrase ok",
                                                            "display_name": "Member"})
    assert r.status_code == 200, r.text


async def _listed(client) -> dict:
    return (await client.get("/api/n8n/instances")).json()


async def test_a_session_switch_leaves_the_installation_default_alone(c, outbox):
    await p1._setup_owner(c)
    _inst("one")
    _inst("two")
    async with _client() as member:
        await _member(c, member)
        assert (await member.post("/api/n8n/instances/two/activate")).status_code == 200
        listed = await _listed(member)
        assert (listed["active_id"], listed["default_id"]) == ("two", "one")
        assert [i["id"] for i in listed["instances"] if i["default"]] == ["one"]
    # An administrator's own switch is a session switch as well.
    assert (await c.post("/api/n8n/instances/two/activate")).status_code == 200
    assert config.get_default_instance_id() == "one"


async def test_only_an_installation_administrator_sets_the_default(c, outbox, caplog):
    await p1._setup_owner(c)
    _inst("one")
    _inst("two")
    async with _client() as member:
        await _member(c, member)
        refused = await member.post("/api/n8n/instances/two/default")
        assert refused.status_code == 403 and refused.json()["detail"] == "Installation administrator required"
        assert config.get_default_instance_id() == "one"

        assert (await c.post("/api/n8n/instances/one/activate")).status_code == 200
        with caplog.at_level(logging.WARNING, logger="agd.audit"):
            done = await c.post("/api/n8n/instances/two/default")
        assert done.status_code == 200 and done.json() == {"success": True, "default_id": "two"}
        audit_lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("instance.default_set")]
        assert len(audit_lines) == 1 and '"instance_id": "two"' in audit_lines[0]
        assert "owner@example.com" in audit_lines[0]

        # Stored, and no session's selection moved.
        assert config.get_default_instance_id() == "two"
        mine = await _listed(c)
        assert (mine["active_id"], mine["default_id"]) == ("one", "two")
        assert (await _listed(member))["default_id"] == "two"

    assert (await c.post("/api/n8n/instances/missing/default")).status_code == 404
    assert config.get_default_instance_id() == "two"


async def test_callers_without_a_session_follow_the_default(c, outbox, monkeypatch):
    monkeypatch.setattr(settings, "agd_webhook_token", "")
    await p1._setup_owner(c)
    _inst("one")
    _inst("two")
    assert (await c.post("/api/n8n/instances/two/default")).status_code == 200
    async with _client() as machine:
        sent = await machine.post("/api/errors/webhook", json={"workflow_id": "wf", "error_message": "boom"})
        assert sent.status_code == 200, sent.text
    rows = (await c.get("/api/errors", params={"instance_id": "two"})).json()["errors"]
    assert [row["error_message"] for row in rows] == ["boom"]


async def test_edge_mode_activate_still_sets_the_default(client, caplog):
    _inst("one")
    _inst("two")
    with caplog.at_level(logging.WARNING, logger="agd.audit"):
        assert (await client.post("/api/n8n/instances/two/activate")).status_code == 200
    assert any(r.getMessage().startswith("instance.default_set") for r in caplog.records)
    listed = await _listed(client)
    assert listed["active_id"] == listed["default_id"] == "two"
