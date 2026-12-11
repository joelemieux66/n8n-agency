"""The roles shim: edge identity and the admin token mapped onto viewer/operator/admin."""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from backend import roles
from backend.config import settings


def _req(headers: dict | None = None):
    from starlette.requests import Request

    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "headers": raw, "method": "GET", "path": "/", "query_string": b""})


@pytest.fixture()
def gated(monkeypatch):
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", "tok-123")
    monkeypatch.setattr(settings, "agd_edge_admins", "Boss@Example.com, ops@example.com")


def test_gate_off_means_operator(monkeypatch):
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_admin_token", "")
    assert roles.resolve_role(_req()) == "operator"


def test_gate_off_ignores_the_edge_header(gated, monkeypatch):
    """Nothing verifies the header on an open install, so a listed name is no administrator."""
    monkeypatch.setattr(settings, "agd_require_auth", False)
    listed = _req({"X-Forwarded-User": "boss@example.com"})
    assert roles.resolve_role(listed) == "operator"
    assert roles.resolve_role(_req({"Cf-Access-Authenticated-User-Email": "ops@example.com"})) == "operator"
    assert not roles.is_install_admin(listed)
    assert roles.resolve_role(_req({"Authorization": "Bearer tok-123"})) == "admin"


def test_admin_token_is_admin(gated):
    assert roles.resolve_role(_req({"Authorization": "Bearer tok-123"})) == "admin"
    assert roles.resolve_role(_req({"Authorization": "Bearer wrong"})) == ""


def test_edge_identity_roles(gated):
    assert roles.resolve_role(_req({"Cf-Access-Authenticated-User-Email": "someone@example.com"})) == "operator"
    assert roles.resolve_role(_req({"X-Forwarded-User": "boss@example.com"})) == "admin"
    assert roles.resolve_role(_req()) == ""


def test_has_role_ordering():
    assert roles.has_role("admin", "viewer")
    assert roles.has_role("operator", "operator")
    assert not roles.has_role("viewer", "operator")
    assert not roles.has_role("", "viewer")


def test_require_role_rejects_unknown_name():
    with pytest.raises(ValueError):
        roles.require_role("root")


async def test_require_role_dependency(gated):
    app = FastAPI()

    @app.get("/op", dependencies=[Depends(roles.require_role("operator"))])
    async def op():
        return {"ok": True}

    @app.get("/adm", dependencies=[Depends(roles.require_role("admin"))])
    async def adm():
        return {"ok": True}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/op")).status_code == 401
        edge = {"X-Forwarded-User": "someone@example.com"}
        assert (await c.get("/op", headers=edge)).status_code == 200
        assert (await c.get("/adm", headers=edge)).status_code == 403
        assert (await c.get("/adm", headers={"Authorization": "Bearer tok-123"})).status_code == 200


async def test_install_operator_requires_a_gated_edge_identity(gated, monkeypatch):
    request = _req({"X-Forwarded-User": "someone@example.com"})
    guard = roles.require_install_role("operator")
    await guard(request)
    monkeypatch.setattr(settings, "agd_require_auth", False)
    with pytest.raises(HTTPException) as denied:
        await guard(request)
    assert denied.value.status_code == 403
    await guard(_req({"Authorization": "Bearer tok-123"}))
