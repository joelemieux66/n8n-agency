"""Dashboard MCP server over the streamable HTTP transport, in process.

Drives the SDK's own client against a fresh FastAPI app carrying only the
MCP mount, so the whole path (DNS-rebinding allowlist, JSON-RPC
session, tool dispatch) runs on the installed mcp major version.
"""

from __future__ import annotations

import secrets

import httpx2
import pytest
from fastapi import FastAPI
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from backend.modules.dashboard_mcp.server import MCP_PATH, mcp, mount_on

BASE = "http://localhost:3000"


def _fresh_app() -> FastAPI:
    # A new mount per test gives mcp a new session manager; a manager can only
    # be started once, and the client fixture's app never runs lifespans.
    app = FastAPI()
    mount_on(app)
    return app


@pytest.fixture(autouse=True)
def mcp_token(monkeypatch):
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("DASHBOARD_MCP_TOKEN", token)
    return token


def _http(app: FastAPI, token: str, base_url: str = BASE) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=base_url,
                              headers={"Authorization": f"Bearer {token}"})


async def test_initialize_list_tools_and_call(tmp_data_dir, test_db, mcp_token):
    app = _fresh_app()
    async with mcp.session_manager.run(), _http(app, mcp_token) as hc:
        async with streamable_http_client(f"{BASE}{MCP_PATH}/", http_client=hc) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                assert init.server_info.name == "ageniusdesk-dashboard"

                names = {t.name for t in (await session.list_tools()).tools}
                assert {"list_workflows", "list_n8n_instances", "get_status", "search_notes"} <= names

                res = await session.call_tool("list_n8n_instances", {})
                assert not res.is_error


async def test_unlisted_host_is_rejected(tmp_data_dir, mcp_token):
    app = _fresh_app()
    async with mcp.session_manager.run(), _http(app, mcp_token, "http://evil.example") as hc:
        r = await hc.post(
            f"{MCP_PATH}/",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={"Accept": "application/json, text/event-stream"},
        )
    assert r.status_code == 421


async def test_switched_off_is_refused_at_the_transport(tmp_data_dir, mcp_token):
    from backend import features

    features.set_state(override={"dashboard_mcp": False})
    app = _fresh_app()
    async with mcp.session_manager.run(), _http(app, mcp_token) as hc:
        r = await hc.post(f"{MCP_PATH}/", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code == 404 and r.json() == {"detail": "feature_disabled", "feature": "dashboard_mcp"}
