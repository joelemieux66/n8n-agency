"""Owner-session transport (backend/n8n_session.py), the capability enrichment it
feeds, and the External Secrets provider routes built on it."""

import json

import httpx
import pytest
import respx

from backend import auth_gate, n8n_capabilities, n8n_session
from backend.config import add_instance, get_instance_by_id, set_secret, update_instance

N8N = "http://n8n.test:5678"
INST = {"id": "sess01", "name": "Sess", "url": N8N, "api_key": "k", "owner_email": "o@x.test", "owner_password": "pw"}


def _login_route(status=200):
    return respx.post(f"{N8N}/rest/login").mock(
        return_value=httpx.Response(
            status, json={"data": {"id": "u1"}}, headers={"set-cookie": "n8n-auth=tok1; Path=/; Secure; HttpOnly"}
        )
    )


@pytest.fixture(autouse=True)
def _fresh_sessions():
    n8n_session._cookies.clear()
    yield
    n8n_session._cookies.clear()


# ── transport ────────────────────────────────────────────────────────────────


@respx.mock
async def test_login_once_then_cookie_rides_along():
    login = _login_route()
    settings = respx.get(f"{N8N}/rest/settings").mock(
        return_value=httpx.Response(200, json={"data": {"versionCli": "2.37.10"}})
    )
    st, body = await n8n_session.rest(INST, "GET", "/rest/settings")
    assert (st, body["data"]["versionCli"]) == (200, "2.37.10")
    st, _ = await n8n_session.rest(INST, "GET", "/rest/settings")
    assert st == 200
    assert login.call_count == 1
    assert settings.calls.last.request.headers["cookie"] == "n8n-auth=tok1"
    assert (
        login.calls.last.request.content == b'{"emailOrLdapLoginId": "o@x.test", "password": "pw"}'
        or b"pw" in login.calls.last.request.content
    )


@respx.mock
async def test_relogin_once_on_401():
    login = _login_route()
    respx.get(f"{N8N}/rest/license").mock(
        side_effect=[
            httpx.Response(401, json={"message": "Unauthorized"}),
            httpx.Response(200, json={"data": {"license": {}}}),
        ]
    )
    st, _ = await n8n_session.rest(INST, "GET", "/rest/license")
    assert st == 200
    assert login.call_count == 2

    # a second 401 in a row is returned, not looped on
    respx.get(f"{N8N}/rest/roles").mock(return_value=httpx.Response(401, json={}))
    st, _ = await n8n_session.rest(INST, "GET", "/rest/roles")
    assert st == 401
    assert login.call_count == 3


@respx.mock
async def test_no_login_or_refused_login_raise():
    with pytest.raises(n8n_session.SessionUnavailable):
        await n8n_session.rest({"id": "x", "name": "x", "url": N8N}, "GET", "/rest/settings")
    _login_route(status=401)
    with pytest.raises(n8n_session.SessionUnavailable):
        await n8n_session.rest(INST, "GET", "/rest/settings")


async def test_workflow_writes_are_refused():
    for path in ("/rest/workflows/abc", "/rest/credentials", "/rest/executions/1"):
        with pytest.raises(n8n_session.SessionMisuse):
            await n8n_session.rest(INST, "PATCH", path, json={})
    assert n8n_session.has_login(INST)
    assert not n8n_session.has_login({"owner_email": "o@x.test"})


# ── capability enrichment over the session ───────────────────────────────────


class FakeSession:
    def __init__(self, status=200, body=None, login=True, boom=False):
        self.status, self.body, self.login, self.boom = status, body, login, boom
        self.calls = []

    def has_login(self, inst):
        return self.login

    async def rest(self, inst, method, path, json=None, params=None):
        self.calls.append((method, path))
        if self.boom:
            raise n8n_session.SessionUnavailable("refused")
        return self.status, self.body


class AnonClient:
    """/rest/settings answers anonymously without versionCli; everything else 403."""

    async def probe_get(self, inst, path, params=None, *, authed=True, want_body=True, timeout=None):
        if path == "/rest/settings":
            return 200, {"data": {"enterprise": {"saml": False, "ldap": False, "oidc": False}}}
        if path == "/api/v1/workflows":
            return 200, {"data": []}
        return 403, None


async def test_session_fills_version_plan_and_enterprise_map():
    full = {
        "data": {
            "versionCli": "2.37.10",
            "license": {"planName": "Enterprise"},
            "enterprise": {
                "saml": True,
                "oidc": True,
                "ldap": True,
                "externalSecrets": True,
                "logStreaming": True,
                "workerView": False,
            },
        }
    }
    sess = FakeSession(body=full)
    rec = await n8n_capabilities.probe(INST, AnonClient(), sess)
    assert sess.calls == [("GET", "/rest/settings")]
    assert rec["version"] == "2.37.10"
    assert rec["plan"] == "Enterprise"
    assert rec["licensed"] is True
    assert rec["enterprise"]["externalSecrets"] is True and rec["enterprise"]["workerView"] is False
    assert rec["sso"] == {"saml": True, "ldap": True, "oidc": True}
    # licensed + 403 everywhere = frozen key note
    assert any(n.startswith(n8n_capabilities.FROZEN_KEY_NOTE) for n in rec["notes"])


async def test_session_refused_keeps_anonymous_record_with_note():
    rec = await n8n_capabilities.probe(INST, AnonClient(), FakeSession(boom=True))
    assert rec["version"] is None and rec["plan"] is None and rec["enterprise"] == {}
    assert rec["licensed"] is False
    assert any("owner session unavailable" in n for n in rec["notes"])
    rec = await n8n_capabilities.probe(INST, AnonClient(), FakeSession(login=False))
    assert rec["enterprise"] == {} and not any("owner session" in n for n in rec["notes"])


# ── secret provider routes ───────────────────────────────────────────────────


def _as_role(monkeypatch, role):
    async def _fake(_request):
        return {"username": f"{role}-user", "source": "session", "role": role, "email": None}

    monkeypatch.setattr(auth_gate, "current_user", _fake)


TYPES = {
    "data": [
        {
            "type": "infisical",
            "displayName": "Infisical",
            "properties": [
                {
                    "name": "siteURL",
                    "displayName": "Site URL",
                    "type": "string",
                    "required": True,
                    "default": "https://app.infisical.com",
                },
                {
                    "name": "environment",
                    "displayName": "Environment",
                    "type": "options",
                    "default": "prod",
                    "options": [{"name": "prod", "value": "prod"}],
                },
                {
                    "name": "clientSecret",
                    "displayName": "Client secret",
                    "type": "string",
                    "required": True,
                    "typeOptions": {"password": True},
                },
            ],
        }
    ]
}
CONN = {
    "id": "1",
    "name": "infisical",
    "type": "infisical",
    "state": "connected",
    "isEnabled": True,
    "secretsCount": 21,
    "projects": [],
    "settings": {"clientSecret": "should-never-leak"},
}


@pytest.fixture()
def vault_instance(tmp_data_dir):
    add_instance(dict(INST))
    caps = n8n_capabilities._empty_record()
    caps["licensed"] = True
    caps["enterprise"] = {"externalSecrets": True}
    update_instance(INST["id"], {"capabilities": caps})
    return get_instance_by_id(INST["id"])


@respx.mock
async def test_list_hides_settings_and_shapes_types(client, vault_instance, monkeypatch):
    _as_role(monkeypatch, "viewer")
    _login_route()
    respx.get(f"{N8N}/rest/secret-providers/types").mock(return_value=httpx.Response(200, json=TYPES))
    respx.get(f"{N8N}/rest/secret-providers/connections").mock(return_value=httpx.Response(200, json={"data": [CONN]}))
    r = await client.get(f"/api/n8n/secret-providers/instances/{INST['id']}")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert "should-never-leak" not in r.text
    assert body["connections"] == [
        {k: CONN[k] for k in ("id", "name", "type", "state", "isEnabled", "secretsCount", "projects")}
    ]
    props = {p["name"]: p for p in body["types"][0]["properties"]}
    assert props["clientSecret"]["secret"] is True and props["siteURL"]["secret"] is False
    assert props["environment"]["options"] == ["prod"]


async def test_create_refused_when_external_secrets_is_switched_off(client, vault_instance, monkeypatch):
    from backend import features

    _as_role(monkeypatch, "operator")
    features.set_state(override={"external_secrets": False})
    r = await client.post(
        f"/api/n8n/secret-providers/instances/{INST['id']}",
        json={"name": "infisical", "type": "infisical", "settings": {}},
    )
    assert r.status_code == 404 and r.json()["detail"] == "feature_disabled"


async def test_list_unavailable_reasons(client, tmp_data_dir, monkeypatch):
    _as_role(monkeypatch, "viewer")
    add_instance({"id": "nologin", "name": "n", "url": N8N, "api_key": "k"})
    r = await client.get("/api/n8n/secret-providers/instances/nologin")
    assert r.json()["available"] is False and "owner login" in r.json()["reason"]

    add_instance(dict(INST))
    caps = n8n_capabilities._empty_record()
    caps["enterprise"] = {"externalSecrets": False}
    update_instance(INST["id"], {"capabilities": caps})
    r = await client.get(f"/api/n8n/secret-providers/instances/{INST['id']}")
    assert r.json()["available"] is False and "not licensed" in r.json()["reason"]
    assert (await client.get("/api/n8n/secret-providers/instances/nope")).status_code == 404


@respx.mock
async def test_create_resolves_ref_tests_reloads_and_never_stores(install_admin_client, vault_instance, monkeypatch):
    client = install_admin_client  # a `$NAME` in the settings needs installation authority
    _as_role(monkeypatch, "operator")
    _login_route()
    set_secret("INF_CLIENT_SECRET", "real-secret-value")
    create = respx.post(f"{N8N}/rest/secret-providers/connections").mock(
        return_value=httpx.Response(200, json={"data": CONN})
    )
    test = respx.post(f"{N8N}/rest/secret-providers/connections/infisical/test").mock(
        return_value=httpx.Response(200, json={"data": {"success": True, "testState": "connected", "error": None}})
    )
    reload = respx.post(f"{N8N}/rest/secret-providers/connections/infisical/reload").mock(
        return_value=httpx.Response(200, json={"data": {"secretsCount": 21}})
    )
    respx.get(f"{N8N}/rest/secret-providers/connections/infisical").mock(
        return_value=httpx.Response(200, json={"data": CONN})
    )
    body = {
        "name": "infisical",
        "type": "infisical",
        "settings": {"siteURL": "http://vault:8080", "clientSecret": "$INF_CLIENT_SECRET"},
    }
    r = await client.post(f"/api/n8n/secret-providers/instances/{INST['id']}", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["test"]["success"] is True and r.json()["connection"]["secretsCount"] == 21
    assert "should-never-leak" not in r.text and "real-secret-value" not in r.text
    sent = json.loads(create.calls.last.request.content)
    assert sent["providerKey"] == "infisical" and sent["settings"]["clientSecret"] == "real-secret-value"
    assert sent["projectIds"] == [] and sent["isGlobal"] is True
    assert test.call_count == 1 and reload.call_count == 1
    assert "should-never-leak" not in open(tmp_config_path(), encoding="utf-8").read()

    # dangling ref is refused before anything reaches n8n
    r = await client.post(
        f"/api/n8n/secret-providers/instances/{INST['id']}", json={**body, "settings": {"clientSecret": "$NOPE"}}
    )
    assert r.status_code == 400 and create.call_count == 1
    r = await client.post(f"/api/n8n/secret-providers/instances/{INST['id']}", json={**body, "name": "bad name!"})
    assert r.status_code == 400


def tmp_config_path():
    from backend import config

    return config.CONFIG_FILE


@respx.mock
async def test_test_reload_delete_and_role_gate(client, vault_instance, monkeypatch):
    _as_role(monkeypatch, "operator")
    _login_route()
    respx.post(f"{N8N}/rest/secret-providers/connections/infisical/test").mock(
        return_value=httpx.Response(
            200, json={"data": {"success": False, "testState": "error", "error": "401 from vault"}}
        )
    )
    r = await client.post(f"/api/n8n/secret-providers/instances/{INST['id']}/infisical/test")
    assert r.json() == {"success": False, "state": "error", "error": "401 from vault"}
    respx.post(f"{N8N}/rest/secret-providers/connections/infisical/reload").mock(
        return_value=httpx.Response(200, json={"data": {"secretsCount": 3}})
    )
    assert (await client.post(f"/api/n8n/secret-providers/instances/{INST['id']}/infisical/reload")).json()[
        "secretsCount"
    ] == 3
    respx.delete(f"{N8N}/rest/secret-providers/connections/infisical").mock(return_value=httpx.Response(204))
    assert (await client.delete(f"/api/n8n/secret-providers/instances/{INST['id']}/infisical")).json() == {
        "deleted": True
    }

    _as_role(monkeypatch, "viewer")
    assert (await client.delete(f"/api/n8n/secret-providers/instances/{INST['id']}/infisical")).status_code == 403
    assert (
        await client.post(
            f"/api/n8n/secret-providers/instances/{INST['id']}", json={"name": "a", "type": "t", "settings": {}}
        )
    ).status_code == 403


@respx.mock
async def test_session_refused_is_409(client, vault_instance, monkeypatch):
    _as_role(monkeypatch, "viewer")
    _login_route(status=401)
    r = await client.get(f"/api/n8n/secret-providers/instances/{INST['id']}")
    assert r.status_code == 409
