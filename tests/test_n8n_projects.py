"""Mint-on-behalf API keys (backend/n8n_keys.py) and the workspace -> n8n project mapping module."""

import json

import httpx
import pytest
import respx

from backend import auth_gate, n8n_capabilities, n8n_keys, n8n_session, workspace_records
from backend.config import (
    add_instance,
    decrypt_value,
    get_instance_by_id,
    set_instance_workspace,
    workspace_project,
)

N8N = "http://n8n.test:5678"
INST = {
    "id": "proj01",
    "name": "Lab",
    "url": N8N,
    "api_key": "old-key-0000000000",
    "owner_email": "o@x.test",
    "owner_password": "pw",
}
OFFERED = [
    "workflow:list",
    "workflow:read",
    "project:list",
    "project:create",
    "project:manageMembers",
    "user:list",
    "user:read",
    "workflow:move",
    "communityPackage:install",
]


def _as_role(monkeypatch, role):
    async def _fake(_request):
        return {"username": f"{role}-user", "source": "session", "role": role, "email": None}

    monkeypatch.setattr(auth_gate, "current_user", _fake)


def _login():
    return respx.post(f"{N8N}/rest/login").mock(
        return_value=httpx.Response(200, json={"data": {}}, headers={"set-cookie": "n8n-auth=t; Path=/"})
    )


@pytest.fixture(autouse=True)
def _fresh():
    n8n_session._cookies.clear()
    yield
    n8n_session._cookies.clear()


def _caps(monkeypatch, scopes):
    async def _probe(inst, client=None, session=None):
        rec = n8n_capabilities._empty_record()
        rec["licensed"] = True
        rec["features"]["projects"] = True
        rec["key_scopes"] = list(scopes)
        return rec

    monkeypatch.setattr(n8n_capabilities, "probe", _probe)


# ── mint ─────────────────────────────────────────────────────────────────────


@respx.mock
async def test_mint_intersects_scopes_stores_key_and_retires_previous(client, tmp_data_dir, monkeypatch):
    _as_role(monkeypatch, "operator")
    _caps(monkeypatch, OFFERED)
    add_instance({**INST, "agd_key_id": "oldkey"})
    _login()
    respx.get(f"{N8N}/rest/api-keys/scopes").mock(return_value=httpx.Response(200, json={"data": OFFERED}))
    create = respx.post(f"{N8N}/rest/api-keys").mock(
        return_value=httpx.Response(200, json={"data": {"id": "newkey", "rawApiKey": "n8n_api_RAWSECRETVALUE1234"}})
    )
    retire = respx.delete(f"{N8N}/rest/api-keys/oldkey").mock(return_value=httpx.Response(200, json={}))

    r = await client.post(f"/api/n8n/instances/{INST['id']}/api-key/mint", json={"label": "AGD lab"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["key_hint"] == "n8n_...234" and "RAWSECRET" not in r.text
    assert out["scopes"] == 8 and "communityPackage:install" not in out["skipped"]
    assert "workflow:delete" in out["skipped"]
    sent = json.loads(create.calls.last.request.content)
    assert sent["label"] == "AGD lab" and sent["expiresAt"] is None
    assert set(sent["scopes"]) == set(OFFERED) - {"communityPackage:install"}
    assert retire.call_count == 1
    stored = get_instance_by_id(INST["id"])
    assert decrypt_value(stored["api_key"]) == "n8n_api_RAWSECRETVALUE1234"
    assert stored["agd_key_id"] == "newkey" and stored["agd_key_label"] == "AGD lab"
    assert stored["capabilities"]["licensed"] is True
    listed = next(i for i in (await client.get("/api/n8n/instances")).json()["instances"] if i["id"] == INST["id"])
    assert listed["agd_key_label"] == "AGD lab" and listed["key_hint"] == "n8n_...234"


@respx.mock
async def test_mint_refusals(client, tmp_data_dir, monkeypatch):
    _as_role(monkeypatch, "operator")
    add_instance({"id": "nologin", "name": "n", "url": N8N, "api_key": "k"})
    assert (await client.post("/api/n8n/instances/nologin/api-key/mint", json={})).status_code == 409
    assert (await client.post("/api/n8n/instances/nope/api-key/mint", json={})).status_code == 404

    add_instance(dict(INST))
    _login()
    respx.get(f"{N8N}/rest/api-keys/scopes").mock(return_value=httpx.Response(200, json={"data": OFFERED}))
    respx.post(f"{N8N}/rest/api-keys").mock(return_value=httpx.Response(400, json={"message": "label taken"}))
    r = await client.post(f"/api/n8n/instances/{INST['id']}/api-key/mint", json={})
    assert r.status_code == 502 and "label taken" in r.json()["detail"]
    assert decrypt_value(get_instance_by_id(INST["id"])["api_key"]) == "old-key-0000000000"

    _as_role(monkeypatch, "viewer")
    assert (await client.post(f"/api/n8n/instances/{INST['id']}/api-key/mint", json={})).status_code == 403


async def test_mint_expiry_is_unix_seconds():
    class S:
        calls = []

        @staticmethod
        async def rest(inst, method, path, json=None, params=None):
            S.calls.append((method, path, json))
            if path.endswith("/scopes"):
                return 200, {"data": ["workflow:list"]}
            return 200, {"data": {"id": "k", "rawApiKey": "raw"}}

        @staticmethod
        def has_login(inst):
            return True

        unwrap = staticmethod(n8n_session.unwrap)

    import backend.n8n_keys as keys_mod

    orig = keys_mod.n8n_session
    keys_mod.n8n_session = S
    try:
        out = await n8n_keys.mint(INST, "x", expires_days=30)
    finally:
        keys_mod.n8n_session = orig
    assert out["scopes"] == ["workflow:list"]
    exp = S.calls[-1][2]["expiresAt"]
    assert isinstance(exp, int) and exp > 1_700_000_000


async def test_mint_retries_with_suffixed_label_on_collision():
    class S:
        labels = []

        @staticmethod
        async def rest(inst, method, path, json=None, params=None):
            if path.endswith("/scopes"):
                return 200, {"data": ["workflow:list"]}
            S.labels.append(json["label"])
            if json["label"] == "x":
                return 500, {"message": "There is already an entry with this name"}
            return 200, {"data": {"id": "k2", "rawApiKey": "raw2"}}

        @staticmethod
        def has_login(inst):
            return True

        unwrap = staticmethod(n8n_session.unwrap)

    import backend.n8n_keys as keys_mod

    orig = keys_mod.n8n_session
    keys_mod.n8n_session = S
    try:
        out = await n8n_keys.mint(INST, "x")
    finally:
        keys_mod.n8n_session = orig
    assert S.labels[0] == "x" and S.labels[1].startswith("x 20")
    assert out["label"] == S.labels[1] and out["id"] == "k2"


# ── projects ─────────────────────────────────────────────────────────────────


@pytest.fixture()
async def finance(tmp_data_dir, test_db, monkeypatch):
    ws = await workspace_records.create(test_db, org_id="default", name="Finance", color="#123456")
    add_instance(dict(INST))
    set_instance_workspace(INST["id"], ws["id"])
    caps = n8n_capabilities._empty_record()
    caps["licensed"] = True
    caps["features"]["projects"] = True
    caps["key_scopes"] = OFFERED
    from backend.config import update_instance

    update_instance(INST["id"], {"capabilities": caps})
    return ws


PROJECTS = {
    "data": [{"id": "team1", "name": "FinTech", "type": "team"}, {"id": "pers", "name": "Me", "type": "personal"}]
}
USERS = {
    "data": [
        {"id": "u1", "email": "a@x.test", "role": "global:owner"},
        {"id": "u2", "email": "b@x.test", "role": "global:member"},
    ]
}


async def test_list_mappings_reflects_support_and_link_state(client, finance, monkeypatch):
    _as_role(monkeypatch, "viewer")
    r = await client.get(f"/api/workspaces/{finance['id']}/projects")
    assert r.status_code == 200
    row = r.json()["instances"][0]
    assert row["instance_id"] == INST["id"] and row["project"] is None
    assert row["support"] == {
        "projects": True,
        "can_create": True,
        "can_manage_members": True,
        "can_move": True,
        "can_list_users": True,
        "reason": "",
    }
    assert (await client.get("/api/workspaces/ws_nope/projects")).status_code == 404


@respx.mock
async def test_link_existing_then_detail_members_and_move(client, finance, monkeypatch):
    _as_role(monkeypatch, "operator")
    wsid = finance["id"]
    projects = respx.get(f"{N8N}/api/v1/projects").mock(return_value=httpx.Response(200, json=PROJECTS))
    r = await client.put(f"/api/workspaces/{wsid}/projects/{INST['id']}", json={"project_id": "team1"})
    assert r.status_code == 200 and r.json()["project"] == {"id": "team1", "name": "FinTech"}
    assert projects.calls.last.request.headers["X-N8N-API-KEY"] == "old-key-0000000000"
    assert workspace_project(wsid, INST["id"]) == {"id": "team1", "name": "FinTech"}
    r = await client.put(f"/api/workspaces/{wsid}/projects/{INST['id']}", json={"project_id": "pers"})
    assert r.status_code == 404  # personal projects are not linkable

    _login()
    respx.get(f"{N8N}/rest/projects/team1").mock(
        return_value=httpx.Response(
            200, json={"data": {"relations": [{"id": "u1", "email": "a@x.test", "role": "project:admin"}]}}
        )
    )
    respx.get(f"{N8N}/api/v1/users").mock(return_value=httpx.Response(200, json=USERS))
    respx.get(f"{N8N}/api/v1/workflows", params={"limit": "250", "projectId": "team1"}).mock(
        return_value=httpx.Response(200, json={"data": [{"id": "wfA", "name": "Daily", "active": True}]})
    )
    respx.get(f"{N8N}/api/v1/workflows", params={"limit": "250"}).mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {"id": "wfA", "name": "Daily", "active": True},
                    {"id": "wfB", "name": "Backfill", "active": False},
                ]
            },
        )
    )
    r = await client.get(f"/api/workspaces/{wsid}/projects/{INST['id']}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert [p["id"] for p in d["team_projects"]] == ["team1"]
    assert d["members"] == [{"user_id": "u1", "email": "a@x.test", "n8n_role": "project:admin", "role": "admin"}]
    assert [u["id"] for u in d["users"]] == ["u1", "u2"]
    assert [w["id"] for w in d["workflows_inside"]] == ["wfA"]
    assert [w["id"] for w in d["workflows_outside"]] == ["wfB"]

    members = respx.put(f"{N8N}/api/v1/projects/team1/users").mock(return_value=httpx.Response(204))
    r = await client.put(
        f"/api/workspaces/{wsid}/projects/{INST['id']}/members",
        json={"members": [{"user_id": "u2", "role": "operator"}, {"user_id": "u1", "role": "admin"}]},
    )
    assert r.status_code == 200 and r.json()["count"] == 2
    assert json.loads(members.calls.last.request.content) == {
        "relations": [{"userId": "u2", "role": "project:editor"}, {"userId": "u1", "role": "project:admin"}]
    }
    r = await client.put(
        f"/api/workspaces/{wsid}/projects/{INST['id']}/members", json={"members": [{"user_id": "u2", "role": "boss"}]}
    )
    assert r.status_code == 400

    transfer = respx.put(f"{N8N}/api/v1/workflows/wfB/transfer").mock(return_value=httpx.Response(200, json={}))
    respx.put(f"{N8N}/api/v1/workflows/wfZ/transfer").mock(return_value=httpx.Response(403, json={"message": "no"}))
    r = await client.post(f"/api/workspaces/{wsid}/projects/{INST['id']}/move", json={"workflow_ids": ["wfB", "wfZ"]})
    assert r.status_code == 200
    assert r.json()["moved"] == ["wfB"] and r.json()["failed"][0]["id"] == "wfZ"
    assert json.loads(transfer.calls.last.request.content) == {"destinationProjectId": "team1"}

    r = await client.delete(f"/api/workspaces/{wsid}/projects/{INST['id']}")
    assert r.json() == {"unlinked": True}
    assert workspace_project(wsid, INST["id"]) is None
    r = await client.post(f"/api/workspaces/{wsid}/projects/{INST['id']}/move", json={"workflow_ids": ["wfB"]})
    assert r.status_code == 409


@respx.mock
async def test_create_project_named_after_workspace(client, finance, monkeypatch):
    _as_role(monkeypatch, "operator")
    wsid = finance["id"]
    create = respx.post(f"{N8N}/api/v1/projects").mock(return_value=httpx.Response(201, text=""))
    respx.get(f"{N8N}/api/v1/projects").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "newp", "name": "Finance", "type": "team"}]})
    )
    r = await client.put(f"/api/workspaces/{wsid}/projects/{INST['id']}", json={"create": True})
    assert r.status_code == 200, r.text
    assert r.json()["project"] == {"id": "newp", "name": "Finance"}
    assert json.loads(create.calls.last.request.content) == {"name": "Finance"}

    # a key without project:create is told so before n8n is called
    from backend.config import update_instance

    inst = get_instance_by_id(INST["id"])
    inst["capabilities"]["key_scopes"] = ["project:list"]
    update_instance(INST["id"], {"capabilities": inst["capabilities"]})
    respx.post(f"{N8N}/api/v1/projects").mock(return_value=httpx.Response(403, json={"message": "forbidden"}))
    r = await client.put(f"/api/workspaces/{wsid}/projects/{INST['id']}", json={"create": True})
    assert r.status_code == 409 and "mint a new key" in r.json()["detail"]


async def test_unprobed_or_community_instance_is_refused(client, tmp_data_dir, test_db, monkeypatch):
    _as_role(monkeypatch, "operator")
    ws = await workspace_records.create(test_db, org_id="default", name="Ops")
    add_instance({"id": "ce", "name": "ce", "url": N8N, "api_key": "k"})
    set_instance_workspace("ce", ws["id"])
    r = await client.get(f"/api/workspaces/{ws['id']}/projects")
    assert r.json()["instances"][0]["support"]["projects"] is None
    r = await client.put(f"/api/workspaces/{ws['id']}/projects/ce", json={"create": True})
    assert r.status_code == 409
    assert (await client.get(f"/api/workspaces/{ws['id']}/projects/{INST['id']}")).status_code == 404
