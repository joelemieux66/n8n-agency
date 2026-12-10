"""Tests for the in-app auth gate (F2).

Default OFF is a no-op; flag ON requires an edge-auth header or the admin token.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend import auth_gate


class _Headers:
    def __init__(self, d: dict[str, str]) -> None:
        self._d = {k.lower(): v for k, v in d.items()}

    def get(self, key: str, default=None):
        return self._d.get(key.lower(), default)


class _Req:
    def __init__(self, **headers: str) -> None:
        self.headers = _Headers(headers)


@pytest.fixture
def _gate_on(monkeypatch):
    monkeypatch.setattr(auth_gate.settings, "agd_require_auth", True)
    monkeypatch.setattr(auth_gate.settings, "agd_admin_token", "s3cr3t-admin")


# ── default OFF: no-op ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_gate_off_is_noop(monkeypatch) -> None:
    monkeypatch.setattr(auth_gate.settings, "agd_require_auth", False)
    # No credentials at all, yet it passes because the gate is disabled.
    assert await auth_gate.require_trusted_request(_Req()) is None


# ── flag ON ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_gate_on_no_creds_401(_gate_on) -> None:
    with pytest.raises(HTTPException) as exc:
        await auth_gate.require_trusted_request(_Req())
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_gate_on_edge_header_ok(_gate_on) -> None:
    req = _Req(**{"Cf-Access-Authenticated-User-Email": "user@example.com"})
    assert await auth_gate.require_trusted_request(req) is None


@pytest.mark.asyncio
async def test_gate_on_x_forwarded_user_ok(_gate_on) -> None:
    assert await auth_gate.require_trusted_request(_Req(**{"X-Forwarded-User": "u"})) is None


@pytest.mark.asyncio
async def test_gate_on_admin_token_ok(_gate_on) -> None:
    req = _Req(Authorization="Bearer s3cr3t-admin")
    assert await auth_gate.require_trusted_request(req) is None


@pytest.mark.asyncio
async def test_gate_on_wrong_token_401(_gate_on) -> None:
    with pytest.raises(HTTPException):
        await auth_gate.require_trusted_request(_Req(Authorization="Bearer nope"))


@pytest.mark.asyncio
async def test_gate_on_empty_admin_token_does_not_match(monkeypatch) -> None:
    # An unset admin token must never be satisfiable by an empty/absent bearer.
    monkeypatch.setattr(auth_gate.settings, "agd_require_auth", True)
    monkeypatch.setattr(auth_gate.settings, "agd_admin_token", "")
    with pytest.raises(HTTPException):
        await auth_gate.require_trusted_request(_Req(Authorization="Bearer "))


# ── router coverage ───────────────────────────────────────────────────────────


def _gated_app():
    from fastapi import FastAPI

    from backend.modules.agents.router import router as agents_router
    from backend.modules.docker_mgr.router import router as containers_router

    app = FastAPI()
    app.include_router(agents_router)
    app.include_router(containers_router)
    return app


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/api/containers/status"),
        ("DELETE", "/api/containers/abc123"),
        ("POST", "/api/agents/builder/run"),
        ("POST", "/api/agents/events"),
    ],
)
def test_privileged_routers_reject_anonymous_when_gate_on(_gate_on, method, path) -> None:
    from fastapi.testclient import TestClient

    with TestClient(_gated_app()) as c:
        resp = c.request(method, path, json={})
    assert resp.status_code == 401


def test_privileged_routers_accept_bearer_when_gate_on(_gate_on) -> None:
    from fastapi.testclient import TestClient

    with TestClient(_gated_app()) as c:
        resp = c.get("/api/containers/status", headers={"Authorization": "Bearer s3cr3t-admin"})
    # Past the gate. Docker is not running here, so the handler itself may
    # fail; anything but 401 proves the dependency let the request through.
    assert resp.status_code != 401
