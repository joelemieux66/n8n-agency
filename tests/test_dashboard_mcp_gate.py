"""Dashboard MCP transport gate: DASHBOARD_MCP_TOKEN or an operator identity when auth is on (CE parity)."""

from starlette.requests import Request

from backend.config import settings
from backend.modules.dashboard_mcp.server import mcp_access_status


def _req(headers: dict | None = None) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "method": "POST", "path": "/api/mcp-dashboard/", "headers": raw,
                    "query_string": b"", "client": ("127.0.0.1", 1)})


async def test_authentication_required_when_edge_gate_off(monkeypatch):
    monkeypatch.setattr(settings, "agd_require_auth", False)
    assert await mcp_access_status(_req()) == 401


async def test_token_or_identity_when_auth_on(monkeypatch):
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", "admin-tok")
    monkeypatch.setenv("DASHBOARD_MCP_TOKEN", "mcp-tok")
    assert await mcp_access_status(_req()) == 401
    assert await mcp_access_status(_req({"Authorization": "Bearer nope"})) == 401
    assert await mcp_access_status(_req({"Authorization": "Bearer mcp-tok"})) == 0
    assert await mcp_access_status(_req({"Authorization": "Bearer admin-tok"})) == 0


async def test_transport_refuses_anonymous_when_auth_on(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setenv("DASHBOARD_MCP_TOKEN", "mcp-tok")
    r = await client.post("/api/mcp-dashboard/", json={}, headers={"Accept": "application/json, text/event-stream"})
    assert r.status_code == 401
