"""Auth hardening (issue #26): bearer compare, /ws origin, framing headers, safe_next, forwarded host."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import auth_gate
from backend.auth import bootstrap as auth_bootstrap
from backend.auth import limits, middleware, mode
from backend.auth.sso_web import safe_next
from backend.config import settings

TOKEN = "s3cr3t-admin"
ORIGIN = "http://test"
OWNER = {"email": "owner@example.com", "password": "correct horse battery", "display_name": "Owner", "org_name": "Acme"}


def _req(headers: dict | None = None) -> Request:
    raw = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    return Request({"type": "http", "method": "GET", "path": "/api/status", "headers": raw, "query_string": b"",
                    "client": ("127.0.0.1", 1), "scheme": "http", "server": ("test", 80)})


# ── admin bearer ──────────────────────────────────────────────────────────────


def test_admin_bearer_matches_only_the_exact_token(monkeypatch):
    monkeypatch.setattr(settings, "agd_admin_token", TOKEN)
    assert auth_gate._admin_token_ok(_req({"Authorization": f"Bearer {TOKEN}"})) is True
    assert auth_gate._admin_token_ok(_req({"Authorization": f"Bearer {TOKEN}x"})) is False
    assert auth_gate._admin_token_ok(_req({"Authorization": f"Bearer {TOKEN[:-1]}"})) is False
    assert auth_gate._admin_token_ok(_req({"Authorization": "Bearer "})) is False
    assert auth_gate._admin_token_ok(_req()) is False


def test_admin_bearer_is_refused_when_no_token_is_configured(monkeypatch):
    monkeypatch.setattr(settings, "agd_admin_token", "")
    assert auth_gate._admin_token_ok(_req({"Authorization": "Bearer "})) is False
    assert auth_gate._admin_token_ok(_req({"Authorization": "Bearer anything"})) is False


def test_admin_bearer_with_non_ascii_bytes_is_refused_not_raised(monkeypatch):
    monkeypatch.setattr(settings, "agd_admin_token", TOKEN)
    assert auth_gate._admin_token_ok(_req({"Authorization": "Bearer s3cr3t-\xe9dmin"})) is False


# ── safe_next ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", ["/", "/fleet", "/settings/account", "/errors?executionId=7", "/workflows/abc#x"])
def test_safe_next_keeps_a_same_site_path(value):
    assert safe_next(value) == value


@pytest.mark.parametrize("value", [
    None, "", "fleet", "https://evil.example", "//evil.example", "/\\evil.example", "/a\\b",
    "/\t/evil.example", "/\n/evil.example", "/\r/evil.example", "/fleet\x00", "/fleet\x7f", "\t//evil.example",
])
def test_safe_next_refuses_off_site_and_control_characters(value):
    assert safe_next(value) == "/"


# ── /ws origin ────────────────────────────────────────────────────────────────


@pytest.fixture()
def edge(monkeypatch):
    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_admin_token", TOKEN)
    monkeypatch.setattr(settings, "agd_public_url", "")
    monkeypatch.setattr(settings, "agd_cors_extra_origins", "")
    monkeypatch.setattr(settings, "agd_trust_forwarded_for", False)


def _ws_opens(headers: dict[str, str] | None = None) -> int | None:
    """None when the upgrade is accepted, else the close code."""
    from backend.main import app

    try:
        with TestClient(app).websocket_connect("/ws", headers=headers or {}):
            return None
    except WebSocketDisconnect as exc:
        return exc.code


def test_ws_refuses_another_sites_origin(edge):
    assert _ws_opens({"Origin": "https://evil.example"}) == 4403
    assert _ws_opens({"Origin": "null"}) == 4403


def test_ws_refuses_another_sites_origin_even_with_a_valid_identity(edge, monkeypatch):
    monkeypatch.setattr(settings, "agd_require_auth", True)
    assert _ws_opens({"Origin": "https://evil.example", "X-Forwarded-User": "ops@example.com"}) == 4403
    assert _ws_opens({"Origin": "https://evil.example", "Authorization": f"Bearer {TOKEN}"}) == 4403


def test_ws_accepts_its_own_host_and_clients_without_an_origin(edge):
    assert _ws_opens() is None
    assert _ws_opens({"Origin": "http://testserver"}) is None
    # TLS ends at the proxy: the scheme differs, the host does not.
    assert _ws_opens({"Origin": "https://testserver"}) is None


def test_ws_accepts_the_public_url_origin(edge, monkeypatch):
    monkeypatch.setattr(settings, "agd_public_url", "https://agd.example.com")
    assert _ws_opens({"Origin": "https://agd.example.com"}) is None
    assert _ws_opens({"Origin": "https://other.example.com"}) == 4403


def test_ws_reads_the_forwarded_host_only_behind_a_configured_proxy(edge, monkeypatch):
    headers = {"Origin": "https://agd.example.com", "X-Forwarded-Host": "agd.example.com"}
    assert _ws_opens(headers) == 4403
    monkeypatch.setattr(settings, "agd_trust_forwarded_for", True)
    assert _ws_opens(headers) is None


def test_ws_origin_ok_unit(edge):
    assert middleware.ws_origin_ok(_req()) is True
    assert middleware.ws_origin_ok(_req({"Origin": "http://test", "Host": "test"})) is True
    assert middleware.ws_origin_ok(_req({"Origin": "http://evil.example", "Host": "test"})) is False
    assert middleware.ws_origin_ok(_req({"Origin": "not a url", "Host": "test"})) is False


# ── framing ───────────────────────────────────────────────────────────────────


async def test_responses_forbid_framing(client):
    for path in ("/api/status", "/login", "/"):
        r = await client.get(path)
        # The full policy is checked in tests/test_csp.py.
        assert "frame-ancestors 'none'" in r.headers.get("content-security-policy", ""), path
        assert r.headers.get("x-frame-options") == "DENY", path


async def test_a_response_with_its_own_csp_keeps_it(client, tmp_path, monkeypatch):
    from backend.modules.modules import static_router

    mod = tmp_path / "modules" / "demo" / "static"
    mod.mkdir(parents=True)
    (mod / "view.js").write_text("export default 1;\n")
    monkeypatch.setattr(static_router, "COMMUNITY_MODULES_DIR", tmp_path / "modules")
    r = await client.get("/modules/demo/static/view.js")
    assert r.status_code == 200
    assert r.headers.get("content-security-policy") == "sandbox"
    assert "x-frame-options" not in r.headers


# ── CSRF: X-Forwarded-Host ────────────────────────────────────────────────────


@pytest.fixture()
async def session_client(monkeypatch, tmp_data_dir, test_db):
    mode.reset_warnings()
    limits.reset_ip_limits()
    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    monkeypatch.setattr(settings, "agd_hibp_check", False)
    monkeypatch.setattr(settings, "agd_admin_token", "")
    monkeypatch.setattr(settings, "agd_edge_admins", "")
    monkeypatch.setattr(settings, "agd_public_url", "")
    monkeypatch.setattr(settings, "agd_cors_extra_origins", "")
    monkeypatch.setattr(settings, "agd_trust_forwarded_for", False)
    await auth_bootstrap.bootstrap(test_db)
    from backend.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert (await c.post("/api/auth/setup", json=OWNER)).status_code == 200
        yield c


async def test_csrf_ignores_the_forwarded_host_without_a_configured_proxy(session_client, monkeypatch):
    spoofed = {"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"}
    r = await session_client.patch("/api/auth/me", json={"display_name": "X"}, headers=spoofed)
    assert r.status_code == 403 and r.json()["detail"] == "csrf_origin_mismatch"

    monkeypatch.setattr(settings, "agd_trust_forwarded_for", True)
    proxied = {"Origin": "https://agd.example.com", "X-Forwarded-Host": "agd.example.com",
               "X-Forwarded-Proto": "https"}
    r = await session_client.patch("/api/auth/me", json={"display_name": "Proxied"}, headers=proxied)
    assert r.status_code == 200
    r = await session_client.patch("/api/auth/me", json={"display_name": "X"},
                                   headers={**proxied, "Origin": "https://evil.example"})
    assert r.status_code == 403
