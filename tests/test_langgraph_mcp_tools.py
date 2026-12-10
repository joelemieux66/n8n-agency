"""MCP servers as fleet tools: only read-only tools bind (Enterprise adaptation of CE tools_mcp)."""

from types import SimpleNamespace

from backend.modules.langgraph_agent import tools_mcp


def _defn(server, name, ann=None):
    return {"type": "function",
            "function": {"name": f"mcp_{server}_{name}", "description": name,
                         "parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}},
            "_mcp_server_id": server, "_mcp_tool_name": name, "_mcp_annotations": ann or {}}


async def test_prefetch_binds_only_read_only(monkeypatch):
    from backend.modules.assistant import mcp_client

    monkeypatch.setattr(mcp_client, "get_mcp_servers", lambda: [{"id": "psa", "enabled": True},
                                                                {"id": "off", "enabled": False}])

    async def discover(server):
        return [_defn("psa", "search_tickets", {"readOnlyHint": True}),
                _defn("psa", "create_ticket", {"readOnlyHint": False}),
                _defn("psa", "mystery")]

    monkeypatch.setattr(mcp_client, "discover_tools", discover)
    monkeypatch.setattr(tools_mcp, "_CACHE", {})
    monkeypatch.setattr(tools_mcp, "_wrap", lambda d: SimpleNamespace(
        name=f"mcp__{d['_mcp_server_id']}__{d['_mcp_tool_name']}", description=d["function"]["description"]))
    n = await tools_mcp.prefetch_all(force=True)
    assert n == 1
    assert [t["name"] for t in tools_mcp.catalog()] == ["mcp__psa__search_tickets"]
    assert len(tools_mcp.resolve_cached(["mcp:psa:search_tickets", "mcp__psa__create_ticket"])) == 1


def test_names():
    assert tools_mcp.canonical("mcp:a:b") == "mcp__a__b"
    assert tools_mcp.is_mcp_name("mcp__a__b") and not tools_mcp.is_mcp_name("list_workflows")


def test_normalize_keeps_annotations():
    from backend.modules.assistant.mcp_client import _normalize_tool

    t = _normalize_tool({"name": "x", "inputSchema": {}, "annotations": {"readOnlyHint": True}}, {"id": "s"})
    assert t["_mcp_annotations"] == {"readOnlyHint": True}
