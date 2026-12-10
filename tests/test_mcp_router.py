"""Tests for backend.modules.assistant.mcp_router — MCP server CRUD endpoints."""

from unittest.mock import AsyncMock, patch

import pytest

pytestmark = pytest.mark.usefixtures("install_admin_client")


class TestMCPServerList:
    async def test_list_empty(self, client):
        resp = await client.get("/api/mcp/servers")
        assert resp.status_code == 200
        assert resp.json()["servers"] == []

    async def test_list_with_servers(self, client, tmp_data_dir):
        from backend.modules.assistant.mcp_client import save_mcp_servers
        save_mcp_servers([{
            "id": "s1", "name": "TestMCP", "url": "http://test:8080",
            "token": "secret-token", "description": "Test server",
            "enabled": True, "instances": [],
        }])

        resp = await client.get("/api/mcp/servers")
        servers = resp.json()["servers"]
        assert len(servers) == 1
        assert servers[0]["name"] == "TestMCP"
        # Token should be masked
        assert servers[0]["token_hint"] == "configured"
        assert "secret-token" not in str(servers[0])

    async def test_list_dollar_ref_token(self, client, tmp_data_dir):
        from backend.modules.assistant.mcp_client import save_mcp_servers
        save_mcp_servers([{
            "id": "s1", "name": "MCP", "url": "http://test:8080",
            "token": "$MCP_TOKEN", "enabled": True, "instances": [],
        }])

        resp = await client.get("/api/mcp/servers")
        servers = resp.json()["servers"]
        assert servers[0]["token_hint"] == "$MCP_TOKEN"


class TestMCPServerDelete:
    async def test_delete_not_found(self, client):
        resp = await client.delete("/api/mcp/servers/nonexistent")
        assert resp.status_code == 404

    async def test_delete_server(self, client, tmp_data_dir):
        from backend.modules.assistant.mcp_client import save_mcp_servers
        save_mcp_servers([{
            "id": "s1", "name": "Test", "url": "http://test:8080",
            "token": "", "enabled": True, "instances": [],
        }])

        resp = await client.delete("/api/mcp/servers/s1")
        assert resp.status_code == 200
        assert resp.json()["success"] is True

        # Verify gone
        resp = await client.get("/api/mcp/servers")
        assert resp.json()["servers"] == []


class TestMCPServerUpdate:
    async def test_update_not_found(self, client):
        resp = await client.put("/api/mcp/servers/nope", json={"name": "x"})
        assert resp.status_code == 404

    async def test_update_name(self, client, tmp_data_dir):
        from backend.modules.assistant.mcp_client import save_mcp_servers
        save_mcp_servers([{
            "id": "s1", "name": "Old", "url": "http://test:8080",
            "token": "", "enabled": True, "instances": [],
        }])

        resp = await client.put("/api/mcp/servers/s1", json={"name": "New Name"})
        assert resp.status_code == 200

        resp = await client.get("/api/mcp/servers")
        assert resp.json()["servers"][0]["name"] == "New Name"


class TestMCPAllTools:
    async def test_list_all_tools(self, client):
        with patch("backend.modules.assistant.mcp_client.get_all_mcp_tools",
                    new_callable=AsyncMock, return_value=([], {})):
            resp = await client.get("/api/mcp/tools")
            assert resp.status_code == 200
            data = resp.json()
            # 8 n8n tools + 6 workspace (harness) tools
            assert data["builtin_count"] == 14
            assert data["mcp_count"] == 0
