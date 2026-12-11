"""Identity module: OIDC/SAML config and MFA enforcement over the owner session (backend/modules/n8n_identity)."""

import json

import httpx
import pytest
import respx

from backend import auth_gate, n8n_capabilities, n8n_session
from backend.config import add_instance, set_secret, update_instance

N8N = "http://n8n.test:5678"
INST = {"id": "idn01", "name": "Lab", "url": N8N, "api_key": "k", "owner_email": "o@x.test", "owner_password": "pw"}
SETTINGS = {
    "data": {
        "sso": {
            "managedByEnv": False,
            "oidc": {
                "loginEnabled": False,
                "loginUrl": "https://lab/rest/sso/oidc/login",
                "callbackUrl": "https://lab/rest/sso/oidc/callback",
            },
        },
        "mfa": {"enabled": True, "enforced": False},
    }
}
OIDC = {
    "data": {
        "clientId": "cid",
        "clientSecret": "stored-secret-never-shown",
        "discoveryEndpoint": "https://idp/.well-known/openid-configuration",
        "loginEnabled": False,
        "prompt": "select_account",
        "additionalScopes": "",
        "rpInitiatedLogoutEnabled": False,
    }
}
SAML = {"data": {"loginEnabled": False, "loginLabel": "", "metadataUrl": "", "metadata": "<xml/>", "entityID": "e"}}


def _as_role(monkeypatch, role):
    async def _fake(_request):
        return {"username": f"{role}-user", "source": "session", "role": role, "email": None}

    monkeypatch.setattr(auth_gate, "current_user", _fake)


def _login():
    respx.post(f"{N8N}/rest/login").mock(
        return_value=httpx.Response(200, json={"data": {}}, headers={"set-cookie": "n8n-auth=t; Path=/"})
    )


@pytest.fixture(autouse=True)
def _fresh():
    n8n_session._cookies.clear()
    yield
    n8n_session._cookies.clear()


@pytest.fixture()
def sso_instance(tmp_data_dir):
    add_instance(dict(INST))
    caps = n8n_capabilities._empty_record()
    caps["licensed"] = True
    caps["enterprise"] = {"oidc": True, "saml": True, "ldap": True}
    update_instance(INST["id"], {"capabilities": caps})


@respx.mock
async def test_get_identity_hides_secret_and_metadata(client, sso_instance, monkeypatch):
    _as_role(monkeypatch, "viewer")
    _login()
    respx.get(f"{N8N}/rest/settings").mock(return_value=httpx.Response(200, json=SETTINGS))
    respx.get(f"{N8N}/rest/sso/oidc/config").mock(return_value=httpx.Response(200, json=OIDC))
    respx.get(f"{N8N}/rest/sso/saml/config").mock(return_value=httpx.Response(200, json=SAML))
    r = await client.get(f"/api/n8n/identity/instances/{INST['id']}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["available"] is True
    assert d["urls"]["callback"] == "https://lab/rest/sso/oidc/callback"
    assert d["mfa"] == {"enabled": True, "enforced": False}
    assert d["oidc"]["clientId"] == "cid" and d["oidc"]["has_secret"] is True
    assert d["saml"]["has_metadata"] is True and d["saml"]["entityID"] == "e"
    assert "stored-secret-never-shown" not in r.text and "<xml/>" not in r.text


async def test_writes_refused_when_sso_ldap_is_switched_off(client, sso_instance, monkeypatch):
    from backend import features

    _as_role(monkeypatch, "admin")
    features.set_state(override={"sso_ldap": False})
    base = f"/api/n8n/identity/instances/{INST['id']}"
    oidc = {"clientId": "cid", "clientSecret": "", "discoveryEndpoint": "https://idp/.well-known/openid-configuration"}
    for path, body in (("oidc", oidc), ("saml", {"metadata": "<xml/>"}), ("mfa", {"enforced": True})):
        r = await client.put(f"{base}/{path}", json=body)
        assert r.status_code == 404 and r.json()["detail"] == "feature_disabled", (path, r.text)


async def test_get_identity_unavailable(client, tmp_data_dir, monkeypatch):
    _as_role(monkeypatch, "viewer")
    add_instance({"id": "nologin", "name": "n", "url": N8N, "api_key": "k"})
    r = await client.get("/api/n8n/identity/instances/nologin")
    assert r.json()["available"] is False and "owner login" in r.json()["reason"]
    add_instance(dict(INST))
    caps = n8n_capabilities._empty_record()
    caps["enterprise"] = {"oidc": False, "saml": False, "ldap": False, "projects": True}
    update_instance(INST["id"], {"capabilities": caps})
    r = await client.get(f"/api/n8n/identity/instances/{INST['id']}")
    assert r.json()["available"] is False and "not licensed" in r.json()["reason"]


@respx.mock
async def test_save_oidc_resolves_ref_or_keeps_stored_secret(install_admin_client, sso_instance, monkeypatch):
    client = install_admin_client
    _as_role(monkeypatch, "admin")
    _login()
    set_secret("OIDC_SECRET", "real-oidc-secret")
    respx.get(f"{N8N}/rest/sso/oidc/config").mock(return_value=httpx.Response(200, json=OIDC))
    save = respx.post(f"{N8N}/rest/sso/oidc/config").mock(return_value=httpx.Response(200, json=OIDC))
    body = {"clientId": "cid2", "clientSecret": "$OIDC_SECRET", "discoveryEndpoint": "https://idp/.well-known/x"}
    r = await client.put(f"/api/n8n/identity/instances/{INST['id']}/oidc", json=body)
    assert r.status_code == 200, r.text
    sent = json.loads(save.calls.last.request.content)
    assert sent["clientSecret"] == "real-oidc-secret" and sent["clientId"] == "cid2" and sent["loginEnabled"] is False
    assert "real-oidc-secret" not in r.text and "stored-secret" not in r.text
    assert r.json()["oidc"]["has_secret"] is True

    # blank secret: the stored one is echoed back so n8n does not blank it
    r = await client.put(f"/api/n8n/identity/instances/{INST['id']}/oidc", json={**body, "clientSecret": ""})
    assert r.status_code == 200
    assert json.loads(save.calls.last.request.content)["clientSecret"] == "stored-secret-never-shown"

    assert (
        await client.put(f"/api/n8n/identity/instances/{INST['id']}/oidc", json={**body, "clientSecret": "$NOPE"})
    ).status_code == 400
    assert (
        await client.put(
            f"/api/n8n/identity/instances/{INST['id']}/oidc", json={**body, "discoveryEndpoint": "http://idp"}
        )
    ).status_code == 400

    _as_role(monkeypatch, "operator")
    assert (await client.put(f"/api/n8n/identity/instances/{INST['id']}/oidc", json=body)).status_code == 403


@respx.mock
async def test_a_workspace_admin_cannot_pick_a_stored_secret_as_the_client_secret(client, sso_instance, monkeypatch):
    from backend.roles import INSTALL_ADMIN_DETAIL

    _as_role(monkeypatch, "admin")
    _login()
    set_secret("OIDC_SECRET", "real-oidc-secret")
    save = respx.post(f"{N8N}/rest/sso/oidc/config").mock(return_value=httpx.Response(200, json=OIDC))
    body = {"clientId": "cid2", "clientSecret": "$OIDC_SECRET", "discoveryEndpoint": "https://idp/.well-known/x"}
    path = f"/api/n8n/identity/instances/{INST['id']}/oidc"
    r = await client.put(path, json=body)
    assert r.status_code == 403 and r.json()["detail"].startswith(INSTALL_ADMIN_DETAIL)
    assert not save.called
    # A typed secret is the workspace admin's own to send.
    r = await client.put(path, json={**body, "clientSecret": "typed-by-the-admin"})
    assert r.status_code == 200, r.text
    assert json.loads(save.calls.last.request.content)["clientSecret"] == "typed-by-the-admin"


@respx.mock
async def test_saml_and_mfa(client, sso_instance, monkeypatch):
    _as_role(monkeypatch, "admin")
    _login()
    save = respx.post(f"{N8N}/rest/sso/saml/config").mock(return_value=httpx.Response(200, json=SAML))
    toggle = respx.post(f"{N8N}/rest/sso/saml/config/toggle").mock(return_value=httpx.Response(204))
    r = await client.put(
        f"/api/n8n/identity/instances/{INST['id']}/saml",
        json={"metadataUrl": "https://idp/meta.xml", "loginLabel": "SSO", "loginEnabled": True},
    )
    assert r.status_code == 200, r.text
    assert json.loads(save.calls.last.request.content)["metadataUrl"] == "https://idp/meta.xml"
    assert json.loads(toggle.calls.last.request.content) == {"loginEnabled": True}
    assert "<xml/>" not in r.text
    assert (
        await client.put(f"/api/n8n/identity/instances/{INST['id']}/saml", json={"loginLabel": "x"})
    ).status_code == 400

    respx.get(f"{N8N}/rest/sso/saml/config/test").mock(
        return_value=httpx.Response(200, json={"data": "https://idp/sso?x"})
    )
    r = await client.post(f"/api/n8n/identity/instances/{INST['id']}/saml/test")
    assert r.json() == {"redirect": "https://idp/sso?x"}

    mfa = respx.post(f"{N8N}/rest/mfa/enforce-mfa").mock(return_value=httpx.Response(200, json={}))
    r = await client.put(f"/api/n8n/identity/instances/{INST['id']}/mfa", json={"enforced": True})
    assert r.status_code == 200 and json.loads(mfa.calls.last.request.content) == {"enforce": True}

    respx.post(f"{N8N}/rest/mfa/enforce-mfa").mock(return_value=httpx.Response(400, json={"message": "mfa disabled"}))
    r = await client.put(f"/api/n8n/identity/instances/{INST['id']}/mfa", json={"enforced": True})
    assert r.status_code == 502 and "mfa disabled" in r.json()["detail"]
