"""The assistant's tool and confirmation paths share the authorized request target."""

import sqlite3
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend import config
from backend.auth import middleware
from backend.modules.assistant import approvals, providers, router, tools
from backend.modules.errors import collector
from backend.modules.knowledge.router import router as knowledge_router
from backend.modules.notes.router import router as notes_router
from backend.modules.second_brain.router import router as brain_router


@pytest.fixture
def assistant_app(tmp_data_dir, monkeypatch):
    from backend.main import session_auth

    config.set_workspace_cache([
        {"id": key, "org_id": org, "name": key}
        for key, org in [("one", "mine"), ("two", "mine"), ("three", "other"), ("empty", "mine")]
    ])
    config.save_config({"active_instance": "i-two", "instances": [
        {"id": f"i-{key}", "workspace_id": key} for key in ("one", "two", "three")
    ]})
    ctx = {
        "org_id": "mine", "user": {"id": "operator"}, "emails": [],
        "session": {"id": "session", "auth_method": "password"},
        "membership": {"org_role": "member",
                       "workspace_roles": {"one": "operator", "two": "viewer", "empty": "operator"}},
    }
    monkeypatch.setattr(config.settings, "agd_auth_mode", "cloud")
    monkeypatch.setattr(middleware, "load_session", AsyncMock(return_value=ctx))
    app = FastAPI()
    app.middleware("http")(session_auth)
    app.include_router(router)
    app.include_router(knowledge_router)
    app.include_router(notes_router)
    app.include_router(brain_router)
    approvals._reset()
    yield app, ctx
    approvals._reset()


async def test_role_and_tenant_are_checked_before_chat_and_confirmation(assistant_app, monkeypatch):
    app, ctx = assistant_app
    chatted: list[str] = []
    executed: list[str] = []

    async def activate(*args, **kwargs):
        executed.append(config.get_active_instance_id())
        return {"success": True}

    upstream = AsyncMock(side_effect=activate)
    monkeypatch.setattr(tools.n8n, "set_workflow_active", upstream)

    async def propose(*args, **kwargs):
        chatted.append(config.get_active_instance_id())
        return {"pending_actions": [approvals.create("set_workflow_active", {"workflow_id": "wf", "active": True})]}

    chat = AsyncMock(side_effect=propose)
    monkeypatch.setattr(providers, "chat", chat)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test",
                           headers={"Origin": "https://test"}) as client:
        client.cookies.set("agd_instance", "i-one")
        response = await client.post("/api/assistant/chat?workspace=one", json={"messages": []})
        assert response.status_code == 200
        proposal = {"id": response.json()["pending_actions"][0]["id"]}
        # A viewer of workspace two is refused there, whatever is selected.
        # A workspace with no instance has no target, also for its operator.
        for workspace in ("two", "empty"):
            for instance in ("i-one", "i-two", "i-three"):
                client.cookies.set("agd_instance", instance)
                for route, body in [("chat", {"messages": []}), ("tools/confirm", proposal)]:
                    response = await client.post(f"/api/assistant/{route}?workspace={workspace}", json=body)
                    assert response.status_code == 403, (workspace, instance, route)
        chat.assert_awaited_once()
        upstream.assert_not_awaited()

        # A selection in another workspace or another tenant is never the target. The request runs
        # against the instance the caller can see in the workspace it names, with the role held there.
        stray = []
        for instance in ("i-two", "i-three"):
            client.cookies.set("agd_instance", instance)
            response = await client.post("/api/assistant/chat?workspace=one", json={"messages": []})
            assert response.status_code == 200
            stray.append({"id": response.json()["pending_actions"][0]["id"]})
        assert chatted == ["i-one", "i-one", "i-one"]
        upstream.assert_not_awaited()

        # A valid operator in another tenant still cannot claim the original action.
        ctx["org_id"] = "other"
        ctx["membership"]["workspace_roles"] = {"three": "operator"}
        client.cookies.set("agd_instance", "i-three")
        assert (await client.post("/api/assistant/tools/confirm?workspace=three", json=proposal)).status_code == 404
        # A different authorized instance within the original tenant cannot claim it either.
        ctx["org_id"] = "mine"
        ctx["membership"]["workspace_roles"] = {"one": "operator", "two": "operator"}
        client.cookies.set("agd_instance", "i-two")
        assert (await client.post("/api/assistant/tools/confirm?workspace=two", json=proposal)).status_code == 404
        for other in stray:
            assert (await client.post("/api/assistant/tools/confirm?workspace=two", json=other)).status_code == 404
        upstream.assert_not_awaited()
        client.cookies.set("agd_instance", "i-one")
        response = await client.post("/api/assistant/tools/confirm?workspace=one", json=proposal)
        assert response.status_code == 200
        upstream.assert_awaited_once_with("wf", True)
        assert executed == ["i-one"]


async def test_recent_errors_use_only_pinned_instance_and_no_empty_pin_calls(monkeypatch):
    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE errors(instance_id TEXT, node_name TEXT, workflow_name TEXT, "
                     "error_message TEXT, occurred_at TEXT)")
        conn.executemany("INSERT INTO errors VALUES (?, 'node', 'workflow', ?, 'today')",
                         [("i-one", "own message"), ("i-two", "other workspace"),
                          ("i-three", "other tenant"), ("", "unassigned error")])

        class Query:
            async def execute(self, sql, args):
                return AsyncMock(fetchall=AsyncMock(return_value=conn.execute(sql, args).fetchall()))

        db = AsyncMock(return_value=Query())
        upstream = AsyncMock()
        monkeypatch.setattr(collector, "get_db", db)
        monkeypatch.setattr(tools.n8n, "get_workflow", upstream)
        with config.use_instance({"id": "i-one"}):
            result = await tools.execute_tool("get_recent_errors", {})
            assert "own message" in result
            assert all(text not in result for text in ("other workspace", "other tenant", "unassigned error"))
        with config.use_instance({}):
            for name in ("get_recent_errors", "get_workflow"):
                assert "unavailable" in await tools.execute_tool(name, {})
        upstream.assert_not_awaited()
        db.assert_awaited_once()

@pytest.mark.parametrize("role", ["member", "owner"])
async def test_global_assistant_resources_require_install_authority(assistant_app, role):
    app, ctx = assistant_app
    ctx["membership"] = {"org_role": role, "workspace_roles": {"one": "viewer"}}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test",
                           headers={"Origin": "https://test"}) as client:
        for method, path in [
            ("GET", "/api/assistant/config"), ("POST", "/api/assistant/config"),
            ("POST", "/api/assistant/jobs"), ("GET", "/api/assistant/models"),
            ("POST", "/api/assistant/test-creds"), ("GET", "/api/assistant/files"),
            ("GET", "/api/assistant/baseline"), ("GET", "/api/mcp/servers"), ("GET", "/api/knowledge/connectors"),
            ("POST", "/api/mcp/servers"), ("GET", "/api/notes/tree"), ("GET", "/api/second-brain/stats"),
        ]:
            assert (await client.request(method, path, json={})).status_code == 403, path
        assert (await client.get("/api/assistant/status")).json() == {"configured": False, "can_configure": False}
        ctx.update(org_id="default", membership={"org_role": "owner"})
        assert (await client.post("/api/assistant/config", json={"provider": "ollama"})).status_code == 200
        assert (await client.get("/api/assistant/status")).json() == {"configured": True, "can_configure": True}
        assert (await client.get("/api/mcp/servers")).status_code == 200


async def test_scoped_chat_excludes_shared_context_and_tools(monkeypatch):
    from backend.modules.assistant import mcp_client

    shared_context = AsyncMock()
    discovery = AsyncMock()
    dispatch = AsyncMock(return_value={"response": "ok"})
    monkeypatch.setattr(providers, "_installation_system_prompt", shared_context)
    monkeypatch.setattr(mcp_client, "get_all_mcp_tools", discovery)
    monkeypatch.setattr(providers, "_dispatch_chat", dispatch)
    await providers.chat([], instructions="installation private instructions")
    _, system, cfg = dispatch.await_args.args
    assert "installation private instructions" not in system
    definitions, mapping = await providers._chat_tools(cfg)
    assert not mapping
    names = {tool["function"]["name"] for tool in definitions}
    assert "list_workflows" in names
    assert all(not name.startswith("workspace_") for name in names)
    for name in ("workspace_read", "mcp_global"):
        result = await providers._dispatch_tool(name, {}, {}, [])
        assert "requires an installation administrator" in result
    shared_context.assert_not_awaited()
    discovery.assert_not_awaited()


@pytest.mark.parametrize(("tool", "mcp"), [("workspace_write", False), ("remote_tool", True)])
def test_installation_proposal_rechecks_authority_at_confirmation(tool, mcp):
    proposal = approvals.create(tool, {}, is_mcp=mcp)
    assert approvals.pop(proposal["id"], installation=False) is None
    assert approvals.pop(proposal["id"], installation=True)["tool"] == tool
