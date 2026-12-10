"""Global agent execution and run output require installation authority on each transport."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend import config
from backend.modules.agent_chat import app as chat_app
from backend.modules.agent_chat import runs
from backend.modules.agents.router import router as agents_router
from backend.modules.langgraph_agent import router as fleet_router
from backend.websocket import ConnectionManager


@pytest.mark.parametrize("org,role", [("default", "member"), ("customer", "owner")])
async def test_fleet_execution_and_sensitive_reads_denied(org, role, monkeypatch):
    monkeypatch.setattr(config.settings, "agd_auth_mode", "cloud")
    app = FastAPI()

    @app.middleware("http")
    async def session(request, call_next):
        request.scope["agd_session"] = {
            "org_id": org, "membership": {"org_role": role, "workspace_roles": {"*": "admin"}}
        }
        return await call_next(request)

    app.include_router(fleet_router)
    app.include_router(agents_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        for method, path in [
            ("GET", "/langgraph/tools"), ("GET", "/langgraph/agents/sample/graph"),
            ("POST", "/langgraph/triage"), ("POST", "/langgraph/runs/sample/resume"),
            ("GET", "/langgraph/runs"), ("GET", "/langgraph/runs/sample"), ("DELETE", "/langgraph/runs/sample"),
            ("GET", "/langgraph/settings"), ("PUT", "/langgraph/settings"),
            ("POST", "/agents/pydantic/run"), ("POST", "/agents/workflows/test/run"),
            ("GET", "/agents/builder/files"), ("GET", "/agents/builder/files/draft"),
            ("POST", "/agents/builder/files/draft"), ("DELETE", "/agents/builder/files/draft"),
            ("POST", "/agents/builder/assist"),
        ]:
            response = await client.request(method, "/api" + path, json={})
            assert response.status_code == 403, (path, response.text)
        assert (await client.get("/api/langgraph/status")).status_code == 200
        assert (await client.get("/api/agents/workflows")).status_code == 200


@pytest.mark.parametrize("event", ["langgraph:run", "agent.started", "agent.completed"])
async def test_global_agent_events_recheck_installation_authority(monkeypatch, event):
    monkeypatch.setattr(config.settings, "agd_auth_mode", "cloud")
    from backend import websocket

    now = {"t": 1000.0}
    monkeypatch.setattr(websocket, "_clock", lambda: now["t"])
    manager = ConnectionManager()
    role = {"org_role": "admin"}

    async def stored_session(ws):
        return {"org_id": "default", "membership": dict(role)}

    monkeypatch.setattr(manager, "session_context", stored_session)
    ws = AsyncMock()
    ws.scope = {"type": "websocket", "headers": []}
    await manager.connect(ws, "default")
    await manager.broadcast(event, {"run_id": "sample"})
    ws.send_text.assert_awaited_once()
    # Demoted in the store. The socket's session is read again once it is older than the bound.
    role["org_role"] = "member"
    now["t"] += websocket.SESSION_CACHE_SECONDS
    await manager.broadcast(event, {"run_id": "sample"})
    ws.send_text.assert_awaited_once()


async def test_slack_invocation_and_resume_require_install_admin(monkeypatch):
    handlers = {}
    bolt = MagicMock()

    def register(name):
        def save(callback):
            handlers[name] = callback
            return callback
        return save

    for decorator in (bolt.event, bolt.command, bolt.action):
        decorator.side_effect = register
    chat_app._register(bolt)
    invoke = AsyncMock()
    monkeypatch.setattr(runs, "invoke", invoke)
    monkeypatch.setenv("AGENT_CHAT_ADMIN_SLACK_ID", "admin")
    client = AsyncMock()
    for uid in ("member", "admin"):
        event = {"channel": "c", "channel_type": "im", "ts": "now", "text": "status", "user": uid}
        command = {"channel_id": "c", "text": "status", "user_id": uid}
        await handlers["message"](event, client)
        await handlers["app_mention"](event, client)
        assert "/infra" not in handlers
        await handlers["/agent"](AsyncMock(), command, client)
        assert invoke.await_count == (3 if uid == "admin" else 0)
    for action in ("approve", "reject"):
        ok, _ = await runs.decide("sample", action, "member", "member", "", client)
        assert not ok
