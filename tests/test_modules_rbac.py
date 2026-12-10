"""The modules router role primitive: viewer reads, operator mutates.

Ported from CE's cross-module review regression (finding C3). Roles are
simulated by patching backend.auth_gate.current_user.
"""

import pytest

import backend.auth_gate as auth_gate


@pytest.fixture(autouse=True)
def gated(monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", "")


def _as_role(monkeypatch, role):
    async def _fake(_request):
        return {"username": f"{role}-user", "source": "session", "role": role, "email": None}

    monkeypatch.setattr(auth_gate, "current_user", _fake)
    # An identified caller, so the edge gate in the session middleware lets the request reach the role check.
    monkeypatch.setattr(auth_gate, "edge_identity", lambda _request: f"{role}-user")
    # The app-level write default resolves the role itself (backend/write_gate.py).
    monkeypatch.setattr("backend.write_gate.resolve_role", lambda _request: role)


async def test_anonymous_is_refused(client):
    assert (await client.get("/api/modules")).status_code == 401


async def test_viewer_can_read_modules(client, monkeypatch):
    _as_role(monkeypatch, "viewer")
    assert (await client.get("/api/modules")).status_code != 403


async def test_viewer_blocked_module_mutations(client, monkeypatch):
    _as_role(monkeypatch, "viewer")
    r = await client.post("/api/modules/discover", json={"repo": "a/b", "ref": "main"})
    assert r.status_code == 403
    r = await client.post("/api/modules/install", json={
        "repo": "a/b", "ref": "main", "resolved_sha": "", "consent": {},
    })
    assert r.status_code == 403


async def test_edge_identity_is_operator(client):
    assert (await client.get("/api/modules", headers={"X-Forwarded-User": "ops@example.com"})).status_code == 200


@pytest.mark.parametrize("method,path,payload", [
    ("POST", "/api/modules/install", {"repo": "example/module"}),
    ("POST", "/api/modules/isolation", {"mode": "in_process"}),
    ("PUT", "/api/modules/sample/endpoints/service", {}),
    ("DELETE", "/api/modules/sample", None),
    ("POST", "/api/langgraph/agents", {"name": "Sample", "code": "pass"}),
])
async def test_tenant_owner_cannot_manage_install_extensions(client, monkeypatch, method, path, payload):
    from backend.auth import middleware, mode

    monkeypatch.setattr(mode, "effective", lambda: "cloud")
    async def tenant_session(_request):
        return {"org_id": "another-org", "org": {}, "membership": {"org_role": "owner"},
                "user": {"id": "tenant-owner"}, "emails": [], "session": {"auth_method": "password", "id": "session"}}

    monkeypatch.setattr(middleware, "load_session", tenant_session)
    response = await client.request(method, path, json=payload, headers={"Origin": "http://test"})
    assert response.status_code == 403
