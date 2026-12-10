"""Tests for backend.modules.assistant.mcp_client — MCP server management with mocked HTTP."""

from unittest.mock import AsyncMock, patch

import httpx

from backend.modules.assistant.mcp_client import (
    _normalize_tool,
    _parse_sse_json,
    _server_visible_to_instance,
    get_mcp_servers,
    save_mcp_servers,
)


class TestParseSSEJson:
    def test_parses_sse_data_line(self):
        text = 'event: message\ndata: {"result": {"tools": []}}\n\n'
        result = _parse_sse_json(text)
        assert result == {"result": {"tools": []}}

    def test_parses_plain_json(self):
        text = '{"result": "ok"}'
        result = _parse_sse_json(text)
        assert result == {"result": "ok"}

    def test_returns_none_for_garbage(self):
        assert _parse_sse_json("not json at all") is None

    def test_skips_invalid_data_lines(self):
        text = "data: not-json\ndata: {\"valid\": true}"
        result = _parse_sse_json(text)
        assert result == {"valid": True}


class TestNormalizeTool:
    def test_mcp_format_tool(self):
        tool = {
            "name": "search_docs",
            "description": "Search documentation",
            "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
        }
        server = {"id": "srv1", "name": "DocServer"}
        result = _normalize_tool(tool, server)
        assert result["type"] == "function"
        assert result["function"]["name"] == "mcp_srv1_search_docs"
        assert "[DocServer]" in result["function"]["description"]
        assert result["_mcp_server_id"] == "srv1"
        assert result["_mcp_tool_name"] == "search_docs"

    def test_openai_format_tool(self):
        tool = {
            "type": "function",
            "function": {
                "name": "query_db",
                "description": "Query the database",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        server = {"id": "srv2", "name": "DBServer"}
        result = _normalize_tool(tool, server)
        assert result["function"]["name"] == "mcp_srv2_query_db"
        assert "[DBServer]" in result["function"]["description"]


class TestServerVisibility:
    def test_global_server_visible_to_all(self):
        server = {"instances": []}
        assert _server_visible_to_instance(server, "any_id") is True
        assert _server_visible_to_instance(server, None) is True

    def test_assigned_server_visible_to_matching(self):
        server = {"instances": ["inst1", "inst2"]}
        assert _server_visible_to_instance(server, "inst1") is True
        assert _server_visible_to_instance(server, "inst2") is True

    def test_assigned_server_hidden_from_non_matching(self):
        server = {"instances": ["inst1"]}
        assert _server_visible_to_instance(server, "inst3") is False

    def test_assigned_server_visible_when_no_instance_id(self):
        server = {"instances": ["inst1"]}
        assert _server_visible_to_instance(server, None) is True


class TestMCPServerConfig:
    def test_get_and_save_servers(self, tmp_data_dir):
        assert get_mcp_servers() == []

        servers = [{"id": "s1", "name": "Test", "url": "http://localhost:8080", "enabled": True}]
        save_mcp_servers(servers)

        loaded = get_mcp_servers()
        assert len(loaded) == 1
        assert loaded[0]["name"] == "Test"


class TestMCPTestServer:
    async def test_streamable_http_success(self, tmp_data_dir):
        from backend.modules.assistant.mcp_client import test_server

        server = {"id": "s1", "name": "Test", "url": "http://test:8080", "token": ""}

        init_resp = httpx.Response(
            200,
            headers={"mcp-session-id": "sess123"},
            json={"result": {}},
            request=httpx.Request("POST", "http://test:8080/mcp"),
        )
        tools_resp = httpx.Response(
            200,
            text='data: {"result": {"tools": [{"name": "t1"}, {"name": "t2"}]}}\n\n',
            request=httpx.Request("POST", "http://test:8080/mcp"),
        )

        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.post.side_effect = [init_resp, tools_resp]
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await test_server(server)
            assert result["connected"] is True
            assert result["tools_count"] == 2
            assert result["protocol"] == "mcp"

    async def test_all_protocols_fail(self, tmp_data_dir):
        from backend.modules.assistant.mcp_client import test_server

        server = {"id": "s1", "name": "Dead", "url": "http://dead:8080", "token": ""}

        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.post.side_effect = httpx.ConnectError("refused")
            instance.get.side_effect = httpx.ConnectError("refused")
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await test_server(server)
            assert result["connected"] is False


class TestMCPExecuteTool:
    async def test_execute_tool_not_found(self, tmp_data_dir):
        from backend.modules.assistant.mcp_client import execute_tool

        result = await execute_tool("nonexistent", "tool_name", {})
        assert "not found" in result

    async def test_execute_tool_streamable(self, tmp_data_dir):
        from backend.modules.assistant.mcp_client import execute_tool

        save_mcp_servers([{
            "id": "s1", "name": "Test", "url": "http://test:8080",
            "token": "", "enabled": True,
        }])

        init_resp = httpx.Response(
            200,
            headers={"mcp-session-id": "sess1"},
            json={"result": {}},
            request=httpx.Request("POST", "http://test:8080/mcp"),
        )
        call_resp = httpx.Response(
            200,
            text='data: {"result": {"content": [{"text": "tool output here"}]}}\n\n',
            request=httpx.Request("POST", "http://test:8080/mcp"),
        )

        with patch("httpx.AsyncClient") as mock_cls:
            instance = AsyncMock()
            instance.post.side_effect = [init_resp, call_resp]
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await execute_tool("s1", "my_tool", {"query": "test"})
            assert "tool output here" in result
