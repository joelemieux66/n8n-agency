"""The session's selected instance: fall back to one the caller can see, and drop a cookie that names none."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from backend.auth.sessions import INSTANCE_COOKIE
from backend.config import add_instance, get_active_instance_id, remove_instance
from tests import test_auth_phase1 as p1
from tests import test_auth_phase4 as p4

local_mode, c, outbox = p1.local_mode, p1.c, p1.outbox  # fixtures re-registered for this module
cloud_mode, cc = p4.cloud_mode, p4.cc
_client = p1._client


def _inst(iid: str, workspace_id: str = "default") -> None:
    add_instance({"id": iid, "name": iid, "url": f"http://{iid}.example", "api_key": "k",
                  "workspace_id": workspace_id})


def _cleared(response) -> bool:
    return any(h.startswith(f"{INSTANCE_COOKIE}=") and "Max-Age=0" in h
               for h in response.headers.get_list("set-cookie"))


@pytest.fixture()
def targets(monkeypatch):
    """Which instance each upstream workflow read was aimed at."""
    from backend.modules.n8n_proxy import client as upstream

    seen: list[str] = []

    async def _read(*args, **kwargs):
        seen.append(get_active_instance_id())
        return {"workflows": []}

    monkeypatch.setattr(upstream, "list_workflows", AsyncMock(side_effect=_read))
    return seen


async def _active(client, **kwargs) -> str:
    return (await client.get("/api/n8n/instances", **kwargs)).json()["active_id"]


async def test_a_removed_selection_falls_back_and_the_cookie_is_dropped(c, targets):
    await p1._setup_owner(c)
    for iid in ("one", "two", "three"):
        _inst(iid)
    assert (await c.post("/api/n8n/instances/three/activate")).status_code == 200
    assert c.cookies.get(INSTANCE_COOKIE) == "three"
    # Another administrator removes it; this browser still sends the cookie.
    assert remove_instance("three")
    r = await c.get("/api/n8n/workflows")
    assert r.status_code == 200 and targets == ["one"]
    assert _cleared(r) and c.cookies.get(INSTANCE_COOKIE) is None
    assert await _active(c) == "one"


async def test_a_selection_outside_the_requested_workspace_falls_back_inside_it(c, targets):
    await p1._setup_owner(c)
    other = (await c.post("/api/workspaces", json={"name": "Other"})).json()["workspace"]["id"]
    empty = (await c.post("/api/workspaces", json={"name": "Empty"})).json()["workspace"]["id"]
    _inst("home-1")
    _inst("other-1", other)
    _inst("other-2", other)
    assert (await c.post("/api/n8n/instances/home-1/activate")).status_code == 200
    r = await c.get("/api/n8n/workflows", headers={"X-AGD-Workspace": other})
    assert r.status_code == 200 and targets == ["other-1"]
    # The selection is still valid elsewhere, so it is kept.
    assert not _cleared(r) and c.cookies.get(INSTANCE_COOKIE) == "home-1"
    assert await _active(c) == "home-1"
    # A workspace with no instance has no target.
    assert await _active(c, headers={"X-AGD-Workspace": empty}) == ""
    assert (await c.get("/api/n8n/workflows", headers={"X-AGD-Workspace": empty})).status_code == 404
    assert targets == ["other-1"]


async def test_deleting_the_selected_instance_clears_the_cookie(c, outbox, targets):
    await p1._setup_owner(c)
    for iid in ("one", "two"):
        _inst(iid)
    async with _client() as other:
        r = await c.post("/api/orgs/default/invites", json={"email": "new@example.com", "org_role": "member",
                                                            "workspace_roles": {"*": "operator"}})
        token = r.json()["link"].split("invite=", 1)[1]
        r = await other.post("/api/auth/invites/accept", json={"token": token, "password": "second passphrase ok",
                                                               "display_name": "Second"})
        assert r.status_code == 200, r.text
        for client in (c, other):
            assert (await client.post("/api/n8n/instances/two/activate")).status_code == 200
        removed = await c.delete("/api/n8n/instances/two")
        assert removed.status_code == 200 and _cleared(removed)
        assert c.cookies.get(INSTANCE_COOKIE) is None and await _active(c) == "one"
        # The other browser's cookie goes on its next request.
        r = await other.get("/api/n8n/workflows")
        assert r.status_code == 200 and targets == ["one"]
        assert _cleared(r) and other.cookies.get(INSTANCE_COOKIE) is None


async def test_deleting_another_instance_keeps_the_selection(c):
    await p1._setup_owner(c)
    for iid in ("one", "two"):
        _inst(iid)
    assert (await c.post("/api/n8n/instances/two/activate")).status_code == 200
    removed = await c.delete("/api/n8n/instances/one")
    assert removed.status_code == 200 and not _cleared(removed)
    assert c.cookies.get(INSTANCE_COOKIE) == "two" and await _active(c) == "two"


async def test_a_new_selection_replaces_a_stale_cookie(c):
    await p1._setup_owner(c)
    for iid in ("one", "two", "three"):
        _inst(iid)
    assert (await c.post("/api/n8n/instances/three/activate")).status_code == 200
    assert remove_instance("three")
    r = await c.post("/api/n8n/instances/two/activate")
    assert r.status_code == 200 and not _cleared(r)
    assert c.cookies.get(INSTANCE_COOKIE) == "two" and await _active(c) == "two"


async def test_logout_clears_the_cookie(c):
    await p1._setup_owner(c)
    _inst("one")
    assert (await c.post("/api/n8n/instances/one/activate")).status_code == 200
    r = await c.post("/api/auth/logout")
    assert r.status_code == 200 and _cleared(r)
    assert c.cookies.get(INSTANCE_COOKIE) is None


async def test_org_switch_clears_the_cookie(cc, outbox, targets):
    me = await p4._signup_and_verify(cc, outbox)
    personal = me["org"]["id"]
    home = (await cc.get("/api/workspaces")).json()["workspaces"][0]["id"]
    _inst("personal-1", home)
    acme = (await cc.post("/api/orgs", json={"name": "Acme Robotics"})).json()["org"]
    acme_ws = (await cc.get("/api/workspaces")).json()["workspaces"][0]["id"]
    _inst("acme-1", acme_ws)
    _inst("acme-2", acme_ws)
    assert (await cc.post("/api/n8n/instances/acme-2/activate")).status_code == 200
    r = await cc.post("/api/auth/org", json={"org_id": personal})
    assert r.status_code == 200 and _cleared(r)
    assert cc.cookies.get(INSTANCE_COOKIE) is None
    assert (await cc.get("/api/n8n/workflows")).status_code == 200 and targets == ["personal-1"]
    # Back in the first org the request falls back to its first instance, not the old selection.
    assert (await cc.post("/api/auth/org", json={"org_id": acme["id"]})).status_code == 200
    assert await _active(cc) == "acme-1"


async def test_a_cookie_naming_another_orgs_instance_is_dropped(cc, outbox, targets):
    await p4._signup_and_verify(cc, outbox)
    home = (await cc.get("/api/workspaces")).json()["workspaces"][0]["id"]
    _inst("mine", home)
    async with _client() as bob:
        await p4._signup_and_verify(bob, outbox, p4.BOB)
        bob_ws = (await bob.get("/api/workspaces")).json()["workspaces"][0]["id"]
        _inst("bobs", bob_ws)
    cc.cookies.set(INSTANCE_COOKIE, "bobs")
    r = await cc.get("/api/n8n/workflows")
    assert r.status_code == 200 and targets == ["mine"]
    assert _cleared(r)
