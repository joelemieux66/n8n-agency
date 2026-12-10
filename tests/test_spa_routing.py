"""Path routing: app paths (/fleet, /settings/account) serve index.html; real 404s stay 404.

The client side (frontend/js/router.js) is checked by tests/js/router_check.mjs.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from backend.auth import bootstrap as auth_bootstrap
from backend.auth import limits, mode
from backend.config import settings

ORIGIN = "http://test"
OWNER = {"email": "owner@example.com", "password": "correct horse battery", "display_name": "Owner", "org_name": "Acme"}


def _client():
    from backend.main import app

    return AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN})


@pytest.fixture()
def local_mode(monkeypatch):
    mode.reset_warnings()
    limits.reset_ip_limits()
    monkeypatch.setattr(settings, "agd_auth_mode", "local")
    monkeypatch.setattr(settings, "agd_hibp_check", False)
    monkeypatch.setattr(settings, "agd_admin_token", "")
    monkeypatch.setattr(settings, "agd_edge_admins", "")
    monkeypatch.setattr(settings, "agd_public_url", "")


@pytest.fixture()
async def c(local_mode, tmp_data_dir, test_db):
    await auth_bootstrap.bootstrap(test_db)
    async with _client() as client:
        yield client


async def test_app_paths_without_session_redirect_to_login_with_next(c):
    r = await c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    r = await c.get("/fleet", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=%2Ffleet"
    r = await c.get("/settings/account?x=1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=%2Fsettings%2Faccount%3Fx%3D1"
    # The workspace of a shared link survives the sign-in.
    r = await c.get("/fleet?ws=ws_acme", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=%2Ffleet%3Fws%3Dws_acme"


async def test_app_paths_with_session_serve_index(c):
    assert (await c.post("/api/auth/setup", json=OWNER)).status_code == 200
    for path in ("/", "/fleet", "/errors", "/workflows/abc123", "/settings/modules",
                 "/notes?path=a/b.md", "/community/demo", "/not-a-view", "/fleet?ws=ws_acme", "/errors?ws=all"):
        r = await c.get(path, follow_redirects=False)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith("text/html"), path
        assert 'src="/js/app.js?v=' in r.text, path
        assert r.headers["cache-control"] == "no-cache, must-revalidate", path


async def test_real_404s_and_assets_are_untouched(c):
    assert (await c.post("/api/auth/setup", json=OWNER)).status_code == 200
    r = await c.get("/api/does-not-exist")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
    for path in ("/css/nope.css", "/brand/nope.svg", "/favicon.ico", "/settings/file.txt", "/modules/x/y"):
        assert (await c.get(path)).status_code == 404, path
    r = await c.get("/css/base.css")
    assert r.status_code == 200 and "text/css" in r.headers["content-type"]
    r = await c.get("/js/router.js")
    assert r.status_code == 200 and "export function parse" in r.text
    assert (await c.get("/login")).status_code == 200
    # The fallback only ever answers index.html: an encoded `../` through it reads no file.
    for path in ("/css/..%2f..%2fbackend%2fmain.py", "/fleet/..%2f..%2fbackend%2fconfig",
                 "/settings/..%2f..%2f..%2fetc%2fhostname", "/..%2fpyproject.toml"):
        r = await c.get(path)
        assert r.status_code in (200, 404), path
        assert "FastAPI" not in r.text and "[project]" not in r.text and "AgeniusDesk —" not in r.text, path
        if r.status_code == 200:
            assert 'src="/js/app.js?v=' in r.text, path
    # A POST to an app path is not a page load.
    assert (await c.post("/fleet", json={})).status_code in (404, 405)


async def test_edge_mode_serves_app_paths(monkeypatch, tmp_data_dir, test_db):
    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    async with _client() as client:
        r = await client.get("/observe?workflow=w1", follow_redirects=False)
        assert r.status_code == 200 and 'src="/js/app.js?v=' in r.text


# Paths the fallback must never answer with the app shell, dotless on purpose:
# the file-name rule does not cover them, only the reserved prefixes do.
NOT_APP = ["/api", "/api/", "/api/nope", "/api/nope/deeper", "/api/settings/account", "/js/nope", "/js/views/nope",
           "/css/nope", "/ws", "/ws/nope", "/modules/nope", "/modules/x/static/nope"]


def _is_shell(r) -> bool:
    return r.headers.get("content-type", "").startswith("text/html") or 'src="/js/app.js' in r.text


@pytest.mark.parametrize("path", NOT_APP)
async def test_fallback_never_serves_the_shell_under_reserved_prefixes(c, path):
    assert (await c.post("/api/auth/setup", json=OWNER)).status_code == 200
    r = await c.get(path, follow_redirects=False)
    assert r.status_code == 404 and not _is_shell(r), (path, r.status_code, r.text[:80])
    if path.startswith("/api/"):
        assert r.headers["content-type"].startswith("application/json"), path


@pytest.mark.parametrize("path", NOT_APP)
async def test_fallback_without_session_does_not_redirect_reserved_prefixes(c, path):
    r = await c.get(path, follow_redirects=False)
    assert r.status_code in (401, 404) and not _is_shell(r), (path, r.status_code, r.headers.get("location"))
    if path.startswith("/api/"):
        assert r.status_code == 401 and r.json()["detail"] == "login_required", path


@pytest.mark.parametrize("require_auth", [False, True])
@pytest.mark.parametrize("path", NOT_APP)
async def test_edge_mode_fallback_keeps_reserved_prefixes(monkeypatch, tmp_data_dir, test_db, path, require_auth):
    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    monkeypatch.setattr(settings, "agd_require_auth", require_auth)
    monkeypatch.setattr(settings, "agd_admin_token", "")
    async with _client() as client:
        r = await client.get(path, follow_redirects=False)
        assert not _is_shell(r), (path, r.status_code, r.text[:80])
        if require_auth and path.startswith("/api/"):
            # The session middleware answers before the mount is reached.
            assert r.status_code == 401 and r.json() == {"detail": "Authentication required"}, path
        else:
            assert r.status_code == 404, (path, r.status_code)
            if path.startswith("/api/"):
                assert r.json() == {"detail": "Not Found"}, path
        # The shell itself is still served: the gate covers /api, not the page.
        r = await client.get("/fleet", follow_redirects=False)
        assert r.status_code == 200 and 'src="/js/app.js?v=' in r.text


_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "router_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_router_client_behaviour():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_app_boot_and_redirects():
    """app.js and api.js against a fake browser: tests/js/app_boot_check.mjs."""
    harness = _HARNESS.with_name("app_boot_check.mjs")
    res = subprocess.run([_NODE, str(harness)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
