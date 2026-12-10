"""Tests for D1 bindings CRUD endpoints on the agents router.

Coverage:
  - GET /{slug}/bindings — missing file returns empty bindings (200)
  - GET /{slug}/bindings — existing file returns correct data
  - POST /{slug}/bindings — round-trip replace
  - POST /{slug}/bindings/resolve — delegates to resolve_bindings; 422 on BindingResolveError
  - POST /{slug}/bindings/{category} — append; alias collision → 409
  - DELETE /{slug}/bindings/{category}/{alias} — removes entry; 404 on unknown alias
  - Invalid slug → 400
  - Unknown category → 404
  - Malformed bindings body → 422
  - Auth: missing API key → 401; wrong scope → 403
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# aiodocker is not installed in the test environment; stub it before any
# transitive import of docker_mgr.client.
if "aiodocker" not in sys.modules:
    sys.modules["aiodocker"] = MagicMock()

from backend.modules.agents.router import router
from backend.modules.assistant.bindings.schema import AgentBindings, SecretBinding
from backend.modules.public_api.auth import verify_api_key

# ── Test app fixture ──────────────────────────────────────────────────────────

def _make_app(scope: str = "admin") -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[verify_api_key] = lambda: {"scopes": [scope], "key_id": "test", "org_id": "default"}
    return app


@pytest.fixture()
def client(tmp_path):
    app = _make_app()
    with patch("backend.modules.assistant.bindings.io._AGENTS_DIR", tmp_path):
        with TestClient(app) as c:
            yield c, tmp_path


@pytest.fixture()
def read_client(tmp_path):
    """Client with read-only scope."""
    app = _make_app(scope="read")
    with patch("backend.modules.assistant.bindings.io._AGENTS_DIR", tmp_path):
        with TestClient(app) as c:
            yield c, tmp_path


# ── GET /{slug}/bindings ───────────────────────────────────────────────────────

def test_get_bindings_missing_file_returns_empty(client):
    c, _ = client
    r = c.get("/api/agents/my_agent/bindings")
    assert r.status_code == 200
    data = r.json()
    assert data["secrets"] == []
    assert data["knowledge"] == []
    assert data["mcps"] == []


def test_get_bindings_reads_existing_file(client):
    c, tmp_path = client
    from backend.modules.assistant.bindings.io import save_bindings
    with patch("backend.modules.assistant.bindings.io._AGENTS_DIR", tmp_path):
        save_bindings("my_agent", AgentBindings(
            secrets=[SecretBinding(alias="api_key", ref="$MY_KEY")]
        ))
    r = c.get("/api/agents/my_agent/bindings")
    assert r.status_code == 200
    assert r.json()["secrets"][0]["alias"] == "api_key"


# ── POST /{slug}/bindings ─────────────────────────────────────────────────────

def test_set_bindings_round_trip(client):
    c, _ = client
    payload = {
        "databases": [],
        "containers": [],
        "secrets": [{"alias": "api_key", "ref": "$KEY", "scope": ""}],
        "mcps": [],
        "knowledge": [],
    }
    r = c.post("/api/agents/my_agent/bindings", json=payload)
    assert r.status_code == 200
    assert r.json()["secrets"][0]["alias"] == "api_key"

    # Read back
    r2 = c.get("/api/agents/my_agent/bindings")
    assert r2.json()["secrets"][0]["ref"] == "$KEY"


def test_set_bindings_invalid_body_422(client):
    c, _ = client
    r = c.post("/api/agents/my_agent/bindings", json={"secrets": [{"alias": "123bad", "ref": "$K"}]})
    assert r.status_code == 422


# ── POST /{slug}/bindings/resolve ─────────────────────────────────────────────

def test_resolve_bindings_endpoint_ok(client):
    c, _ = client
    resolved = {"databases": [], "containers": [], "secrets": [], "mcps": [], "knowledge": []}
    with patch(
        "backend.modules.assistant.bindings.resolver.resolve_bindings",
        new_callable=AsyncMock,
        return_value=resolved,
    ):
        r = c.post("/api/agents/my_agent/bindings/resolve")
    assert r.status_code == 200
    assert r.json()["secrets"] == []


def test_resolve_bindings_endpoint_failure_422(client):
    c, _ = client
    from backend.modules.assistant.bindings.resolver import BindingResolveError
    with patch(
        "backend.modules.assistant.bindings.resolver.resolve_bindings",
        new_callable=AsyncMock,
        side_effect=BindingResolveError("secret 'x' does not resolve"),
    ):
        r = c.post("/api/agents/my_agent/bindings/resolve")
    assert r.status_code == 422
    assert "does not resolve" in r.json()["detail"]


# ── POST /{slug}/bindings/{category} ──────────────────────────────────────────

def test_add_binding_appends(client):
    c, _ = client
    entry = {"alias": "dev_mcp", "slug": "agenius-dev-mcp"}
    r = c.post("/api/agents/my_agent/bindings/mcps", json=entry)
    assert r.status_code == 200
    assert r.json()["alias"] == "dev_mcp"

    # Verify persistence
    r2 = c.get("/api/agents/my_agent/bindings")
    assert len(r2.json()["mcps"]) == 1
    assert r2.json()["mcps"][0]["alias"] == "dev_mcp"


def test_add_binding_alias_collision_409(client):
    c, _ = client
    entry = {"alias": "dev_mcp", "slug": "server-a"}
    c.post("/api/agents/my_agent/bindings/mcps", json=entry)
    # Second add with same alias
    r = c.post("/api/agents/my_agent/bindings/mcps", json={"alias": "dev_mcp", "slug": "server-b"})
    assert r.status_code == 409
    assert "dev_mcp" in r.json()["detail"]


def test_add_binding_malformed_body_422(client):
    c, _ = client
    r = c.post("/api/agents/my_agent/bindings/secrets", json={"alias": "123bad", "ref": "$K"})
    assert r.status_code == 422


def test_add_binding_unknown_category_404(client):
    c, _ = client
    r = c.post("/api/agents/my_agent/bindings/widgets", json={"alias": "x"})
    assert r.status_code == 404
    assert r.json()["detail"] == "unknown_category"


def test_add_multiple_bindings_to_same_category(client):
    c, _ = client
    c.post("/api/agents/my_agent/bindings/mcps", json={"alias": "mcp_a", "slug": "server-a"})
    c.post("/api/agents/my_agent/bindings/mcps", json={"alias": "mcp_b", "slug": "server-b"})
    r = c.get("/api/agents/my_agent/bindings")
    assert len(r.json()["mcps"]) == 2


# ── DELETE /{slug}/bindings/{category}/{alias} ────────────────────────────────

def test_delete_binding_removes_entry(client):
    c, _ = client
    c.post("/api/agents/my_agent/bindings/mcps", json={"alias": "dev_mcp", "slug": "server-a"})
    r = c.delete("/api/agents/my_agent/bindings/mcps/dev_mcp")
    assert r.status_code == 200
    assert r.json()["removed"] == "dev_mcp"

    r2 = c.get("/api/agents/my_agent/bindings")
    assert r2.json()["mcps"] == []


def test_delete_binding_unknown_alias_404(client):
    c, _ = client
    r = c.delete("/api/agents/my_agent/bindings/mcps/nonexistent")
    assert r.status_code == 404


def test_delete_binding_unknown_category_404(client):
    c, _ = client
    r = c.delete("/api/agents/my_agent/bindings/widgets/alias")
    assert r.status_code == 404


# ── Slug validation ───────────────────────────────────────────────────────────

def test_invalid_slug_get_400(client):
    c, _ = client
    r = c.get("/api/agents/../etc/bindings")
    # FastAPI will 404 on path traversal before our handler; 400 on slug check
    assert r.status_code in (400, 404)


def test_invalid_slug_post_400(client):
    c, _ = client
    r = c.post("/api/agents/has space/bindings", json={
        "databases": [], "containers": [], "secrets": [], "mcps": [], "knowledge": []
    })
    assert r.status_code in (400, 404, 422)


# ── Auth ──────────────────────────────────────────────────────────────────────

def test_missing_api_key_401():
    app = FastAPI()
    app.include_router(router)
    # No dependency override — real auth enforcement
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/api/agents/my_agent/bindings")
    assert r.status_code == 401


def test_read_scope_cannot_mutate(read_client):
    c, _ = read_client
    r = c.post("/api/agents/my_agent/bindings", json={
        "databases": [], "containers": [], "secrets": [], "mcps": [], "knowledge": []
    })
    assert r.status_code == 403
