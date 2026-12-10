"""Accounts-mode gaps closed on 2026-11-22: dashboard MCP gate, /api/admin tiers,
n8n-credentials roles, and the n8n events ingest path on the login gate's open list."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

from backend.auth import bootstrap as auth_bootstrap
from backend.auth import limits, middleware, mode
from backend.config import settings
from backend.modules.dashboard_mcp.server import mcp_access_status
from backend.roles import install_role

ORIGIN = "http://test"
OWNER = {"email": "owner@example.com", "password": "correct horse battery", "display_name": "Owner", "org_name": "Acme"}


def _req(headers: dict | None = None, session: dict | None = None, path: str = "/api/mcp-dashboard/") -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "method": "POST", "path": path, "headers": raw, "query_string": b"",
                    "client": ("127.0.0.1", 1), "agd_session": session})


def _ctx(org_id: str, org_role: str, workspace_roles: dict | None = None) -> dict:
    return {"org_id": org_id, "membership": {"org_role": org_role, "workspace_roles": workspace_roles or {}},
            "emails": [], "user": {"id": "u1"}, "session": {"id": "s1", "auth_method": "password"}}


@pytest.fixture()
def local_mode(monkeypatch):
    mode.reset_warnings()
    limits.reset_ip_limits()
    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_hibp_check", False)
    monkeypatch.setattr(settings, "agd_admin_token", "")
    monkeypatch.setattr(settings, "agd_edge_admins", "")
    monkeypatch.setattr(settings, "agd_public_url", "")


# ── unit level ────────────────────────────────────────────────────────────────


async def test_mcp_gate_closed_in_local_mode_without_require_auth(local_mode, monkeypatch):
    monkeypatch.setenv("DASHBOARD_MCP_TOKEN", "mcp-tok")
    assert await mcp_access_status(_req()) == 401
    assert await mcp_access_status(_req({"Authorization": "Bearer mcp-tok"})) == 0
    assert await mcp_access_status(_req(session=_ctx("default", "member", {"*": "viewer"}))) == 403
    assert await mcp_access_status(_req(session=_ctx("default", "member", {"*": "operator"}))) == 403
    assert await mcp_access_status(_req(session=_ctx("org_tenant", "owner"))) == 403


async def test_mcp_gate_stays_closed_in_edge_mode_without_require_auth(monkeypatch):
    monkeypatch.setattr(settings, "agd_auth_mode", "")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    assert await mcp_access_status(_req()) == 401


def test_install_role_needs_the_default_org(local_mode, monkeypatch):
    assert install_role(_req(session=_ctx("default", "owner"))) == "admin"
    assert install_role(_req(session=_ctx("default", "member", {"*": "viewer"}))) == "viewer"
    assert install_role(_req(session=_ctx("org_tenant", "owner"))) == ""
    assert install_role(_req(session=_ctx("default", "member", {"mine": "admin"}))) == ""
    assert install_role(_req(session=_ctx("default", "member", {"*": "admin"}))) == "operator"
    assert install_role(_req()) == ""
    monkeypatch.setattr(settings, "agd_admin_token", "admin-tok")
    assert install_role(_req({"Authorization": "Bearer admin-tok"})) == "admin"


def test_events_ingest_is_on_the_open_list():
    assert middleware.is_open("/api/n8n/events/ingest/inst-1")
    assert not middleware.is_open("/api/n8n/events")
    assert not middleware.is_open("/api/n8n/events/instances/inst-1/source")


# ── over HTTP, local mode ─────────────────────────────────────────────────────


def _client():
    from backend.main import app

    return AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN})


@pytest.fixture()
async def owner(local_mode, tmp_data_dir, test_db):
    await auth_bootstrap.bootstrap(test_db)
    async with _client() as client:
        r = await client.post("/api/auth/setup", json=OWNER)
        assert r.status_code == 200, r.text
        yield client


async def _member(owner_client, email: str, role: str) -> AsyncClient:
    r = await owner_client.post("/api/orgs/default/invites",
                                json={"email": email, "org_role": "member", "workspace_roles": {"*": role}})
    assert r.status_code == 200, r.text
    token = r.json()["link"].split("invite=", 1)[1]
    client = _client()
    r = await client.post("/api/auth/invites/accept", json={"token": token, "password": "member passphrase ok"})
    assert r.status_code == 200, r.text
    return client


async def test_admin_routes_are_tiered_by_role(owner):
    viewer = await _member(owner, "viewer@example.com", "viewer")
    operator = await _member(owner, "operator@example.com", "operator")
    try:
        assert (await viewer.get("/api/admin/secrets")).status_code == 403
        assert (await viewer.get("/api/admin/env")).status_code == 403
        assert (await viewer.post("/api/admin/secrets", json={"name": "X", "value": "y"})).status_code == 403

        assert (await operator.get("/api/admin/secrets")).status_code == 200
        assert (await operator.get("/api/admin/secret-templates")).status_code == 200
        assert (await operator.post("/api/admin/secrets", json={"name": "X", "value": "y"})).status_code == 403
        assert (await operator.get("/api/admin/users")).status_code == 403
        assert (await operator.post("/api/admin/reset")).status_code == 403

        assert (await owner.get("/api/admin/env")).status_code == 200
        assert (await owner.get("/api/admin/users")).status_code == 200
    finally:
        await viewer.aclose()
        await operator.aclose()


async def test_credential_mirror_needs_operator(owner):
    from backend.config import add_instance

    add_instance({"id": "target", "name": "Target", "url": "https://n8n.test", "api_key": "sample"})

    viewer = await _member(owner, "viewer2@example.com", "viewer")
    try:
        r = await viewer.post("/api/n8n-credentials/target/mirror", json={})
        assert r.status_code == 403
        r = await viewer.delete("/api/n8n-credentials/target/SOME_SECRET")
        assert r.status_code == 403
        assert (await viewer.get("/api/n8n-credentials/target/mapped")).status_code != 403
    finally:
        await viewer.aclose()
    async with _client() as anon:
        assert (await anon.get("/api/n8n-credentials/target/mapped")).status_code == 401


async def test_events_ingest_reaches_its_own_bearer_check(owner):
    async with _client() as anon:
        r = await anon.post("/api/n8n/events/ingest/unknown", json=[], headers={"Authorization": "Bearer x"})
        assert r.status_code == 404  # the route answered, not the login gate
        assert (await anon.get("/api/n8n/events")).status_code == 401
