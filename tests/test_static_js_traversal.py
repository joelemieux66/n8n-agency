"""/js/{path} serves frontend modules only: an encoded `../` must not read other files.

Starlette decodes `%2f` before routing, so `/js/..%2f..%2fbackend%2fmain.py` reaches
serve_js with full_path="../../backend/main.py". No session is needed: /js/ is not under /api.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from backend.auth import mode
from backend.config import settings


@pytest.mark.parametrize("path", ["/js/..%2findex.html", "/js/..%2f..%2fbackend%2fmain.py",
                                  "/js/..%2F..%2Fpyproject.toml", "/js/views/..%2f..%2f..%2fbackend%2fconfig.py",
                                  "/js/a%00b"])
async def test_js_route_does_not_leave_frontend_js(monkeypatch, tmp_data_dir, path):
    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    from backend.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(path)
    assert r.status_code == 404, (path, r.status_code, r.text[:80])


async def test_js_route_still_serves_modules(monkeypatch, tmp_data_dir):
    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", "edge")
    from backend.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/js/views/settings.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/javascript")
