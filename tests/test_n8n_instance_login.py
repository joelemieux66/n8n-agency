"""Tests for the /api/n8n/instances/{id}/login endpoint.

Covers the surface added to help beta testers sign into the bundled n8n
instances without SSHing into their LXC to read data/n8n-credentials.txt.
"""

import pytest

from tests import test_auth_phase1 as p1

local_mode, c, outbox = p1.local_mode, p1.c, p1.outbox  # fixtures re-registered for this module


@pytest.mark.asyncio
async def test_login_endpoint_returns_only_browser_url(client, tmp_data_dir):
    from backend.config import add_instance

    add_instance({
        "id": "inst_login_1",
        "name": "beta-prod",
        "url": "http://n8n-prod:5678",
        "api_key": "api-key-xyz",
        "color": "#ff6d5a",
        "owner_email": "tester@beta.local",
        "owner_password": "BetaTester!23",
        "login_url": "https://beta1-n8n.ageniusdesk.com",
    })

    resp = await client.get("/api/n8n/instances/inst_login_1/login")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"url"}
    # login_url is preferred over url when present — browsers need a reachable host.
    assert body["url"] == "https://beta1-n8n.ageniusdesk.com"


@pytest.mark.asyncio
async def test_login_endpoint_falls_back_to_internal_url(client, tmp_data_dir):
    from backend.config import add_instance

    add_instance({
        "id": "inst_login_2",
        "name": "beta-dev",
        "url": "http://n8n-dev:5678",
        "api_key": "api-key-xyz",
        "color": "#a78bfa",
        "owner_email": "tester@beta.local",
        "owner_password": "Secret!23",
        # login_url intentionally omitted
    })

    resp = await client.get("/api/n8n/instances/inst_login_2/login")
    assert resp.status_code == 200
    assert resp.json()["url"] == "http://n8n-dev:5678"


@pytest.mark.asyncio
async def test_login_404_when_no_stored_login(client, tmp_data_dir):
    from backend.config import add_instance

    add_instance({
        "id": "inst_no_login",
        "name": "external-n8n",
        "url": "https://my-n8n.example.com",
        "api_key": "api-key-xyz",
        "color": "#60a5fa",
        # No owner_email / owner_password: user-added instance, not beta-provisioned.
    })

    resp = await client.get("/api/n8n/instances/inst_no_login/login")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_login_404_when_instance_missing(client, tmp_data_dir):
    resp = await client.get("/api/n8n/instances/nope/login")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_instance_list_exposes_has_login_flag(client, tmp_data_dir):
    from backend.config import add_instance

    add_instance({
        "id": "with_login",
        "name": "beta-prod",
        "url": "http://n8n-prod:5678",
        "api_key": "k1",
        "color": "#ff6d5a",
        "owner_email": "tester@beta.local",
        "owner_password": "BetaTester!23",
    })
    add_instance({
        "id": "without_login",
        "name": "external",
        "url": "https://external.example.com",
        "api_key": "k2",
        "color": "#60a5fa",
    })

    resp = await client.get("/api/n8n/instances")
    assert resp.status_code == 200
    by_id = {i["id"]: i for i in resp.json()["instances"]}
    assert by_id["with_login"]["has_login"] is True
    assert by_id["without_login"]["has_login"] is False


# ── #69 review 9: an address stored as a $NAME reference ──────────────────────


def _secret(monkeypatch, name: str, value: str) -> str:
    """Store a secret; the environment copy set_secret makes is undone with the test."""
    from backend.config import set_secret

    monkeypatch.setenv(name, value)
    return set_secret(name, value)


def _login_inst(iid: str, **fields) -> None:
    from backend.config import add_instance

    add_instance({"id": iid, "name": iid, "url": "http://n8n-internal:5678", "api_key": "k",
                  "owner_email": "owner@example.com", "owner_password": "Owner!23", **fields})


async def test_login_resolves_a_reference_in_the_url(client, tmp_data_dir, monkeypatch):
    _login_inst("by-url", url=_secret(monkeypatch, "N8N_PROD_URL", "https://n8n.example.com/"))
    _login_inst("by-login-url", login_url=_secret(monkeypatch, "N8N_PUBLIC_URL", "https://public.example.com/n8n"))
    resp = await client.get("/api/n8n/instances/by-url/login")
    assert resp.status_code == 200 and resp.json() == {"url": "https://n8n.example.com"}
    resp = await client.get("/api/n8n/instances/by-login-url/login")
    assert resp.status_code == 200 and resp.json() == {"url": "https://public.example.com/n8n"}
    # The list keeps the reference; only the login route resolves it.
    listed = {i["id"]: i for i in (await client.get("/api/n8n/instances")).json()["instances"]}
    assert listed["by-url"]["url"] == "$N8N_PROD_URL" and listed["by-login-url"]["login_url"] == "$N8N_PUBLIC_URL"


async def test_login_returns_the_address_and_nothing_else(client, tmp_data_dir, monkeypatch):
    ref = _secret(monkeypatch, "N8N_DSN_LIKE", "https://svc:hunter2pass@n8n.example.com:8443/base/?token=t0psecret#frag")
    _login_inst("with-credentials", url=ref)
    resp = await client.get("/api/n8n/instances/with-credentials/login")
    assert resp.status_code == 200 and resp.json() == {"url": "https://n8n.example.com:8443/base"}
    for leaked in ("hunter2pass", "svc", "t0psecret", "frag"):
        assert leaked not in resp.text


@pytest.mark.parametrize("value", [
    "sk-live-not-an-address-0123456789",
    "ftp://files.example.com/n8n",
    "javascript:alert(1)",
    "https://",
    '{"user": "svc", "password": "hunter2pass"}',
])
async def test_login_never_echoes_a_reference_that_is_not_an_address(client, tmp_data_dir, monkeypatch, value):
    _login_inst("not-a-url", url=_secret(monkeypatch, "SOME_OTHER_SECRET", value))
    resp = await client.get("/api/n8n/instances/not-a-url/login")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "The instance address does not resolve to an http(s) URL"}
    assert value not in resp.text and "SOME_OTHER_SECRET" not in resp.text


async def test_login_does_not_resolve_an_unknown_or_process_reference(client, tmp_data_dir, monkeypatch):
    monkeypatch.setenv("POSTGRES_ADMIN_URL", "https://app:dbpass@db.example.com/agd")
    _login_inst("unknown-ref", url="$NO_SUCH_SECRET")
    _login_inst("process-ref", url="$POSTGRES_ADMIN_URL")
    for iid in ("unknown-ref", "process-ref"):
        resp = await client.get(f"/api/n8n/instances/{iid}/login")
        assert resp.status_code == 404 and "db.example.com" not in resp.text


async def test_login_resolves_only_for_a_caller_who_can_see_the_instance(c, outbox, monkeypatch):
    await p1._setup_owner(c)
    other = (await c.post("/api/workspaces", json={"name": "Other"})).json()["workspace"]["id"]
    ref = _secret(monkeypatch, "N8N_PROD_URL", "https://n8n.example.com")
    _login_inst("hidden", url=ref, workspace_id="default")
    r = await c.post("/api/orgs/default/invites", json={"email": "new@example.com", "org_role": "member",
                                                        "workspace_roles": {other: "operator"}})
    token = r.json()["link"].split("invite=", 1)[1]
    async with p1._client() as member:
        r = await member.post("/api/auth/invites/accept", json={"token": token, "password": "second passphrase ok",
                                                                "display_name": "Second"})
        assert r.status_code == 200, r.text
        resp = await member.get("/api/n8n/instances/hidden/login")
        assert resp.status_code == 404 and "n8n.example.com" not in resp.text
        # Binding a reference to an instance stays with the installation administrator.
        bound = await member.post("/api/n8n/instances", json={"name": "mine", "url": ref, "api_key": "k"})
        assert bound.status_code == 403
    resp = await c.get("/api/n8n/instances/hidden/login")
    assert resp.status_code == 200 and resp.json() == {"url": "https://n8n.example.com"}


def test_browser_address_shapes():
    from backend.modules.n8n_proxy.router import _browser_address

    assert _browser_address("HTTPS://N8N.Example.com:5678/") == "https://n8n.example.com:5678"
    assert _browser_address("http://[::1]:5678/n8n/") == "http://[::1]:5678/n8n"
    assert _browser_address("https://n8n.example.com:notaport") == ""
    assert _browser_address("") == "" and _browser_address("n8n.example.com") == ""
