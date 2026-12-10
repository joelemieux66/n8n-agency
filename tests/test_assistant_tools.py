"""Tests for backend.modules.assistant.tools — tool execution with mocked n8n client."""

import json
from unittest.mock import AsyncMock, patch

from backend.modules.assistant.tools import TOOL_DEFINITIONS, execute_tool


class TestToolDefinitions:
    """Validate tool definition structure."""

    def test_all_tools_have_required_fields(self):
        for tool in TOOL_DEFINITIONS:
            assert tool["type"] == "function"
            func = tool["function"]
            assert "name" in func
            assert "description" in func
            assert "parameters" in func
            assert func["parameters"]["type"] == "object"

    def test_tool_count(self):
        assert len(TOOL_DEFINITIONS) == 14  # 8 n8n + 6 workspace (harness)

    def test_tool_names(self):
        names = {t["function"]["name"] for t in TOOL_DEFINITIONS}
        expected = {
            "list_workflows", "get_workflow", "trigger_workflow",
            "list_executions", "get_execution", "set_workflow_active",
            "import_workflow", "get_recent_errors",
            "workspace_list", "workspace_read", "workspace_write",
            "workspace_append", "workspace_search", "workspace_archive",
        }
        assert names == expected


class TestExecuteTool:
    """Test execute_tool dispatching with mocked n8n client."""

    @patch("backend.modules.assistant.tools.n8n")
    async def test_list_workflows(self, mock_n8n):
        mock_n8n.list_workflows = AsyncMock(return_value={
            "workflows": [
                {"id": "1", "name": "Test WF", "active": True, "trigger_type": "webhook"},
            ],
        })
        result = await execute_tool("list_workflows", {})
        assert "Test WF" in result
        assert "ACTIVE" in result

    @patch("backend.modules.assistant.tools.n8n")
    async def test_list_workflows_empty(self, mock_n8n):
        mock_n8n.list_workflows = AsyncMock(return_value={"workflows": []})
        result = await execute_tool("list_workflows", {})
        assert "No workflows found" in result

    @patch("backend.modules.assistant.tools.n8n")
    async def test_get_workflow(self, mock_n8n):
        mock_n8n.get_workflow = AsyncMock(return_value={"id": "1", "name": "WF", "nodes": []})
        result = await execute_tool("get_workflow", {"workflow_id": "1"})
        parsed = json.loads(result)
        assert parsed["name"] == "WF"

    @patch("backend.modules.assistant.tools.n8n")
    async def test_get_workflow_not_found(self, mock_n8n):
        mock_n8n.get_workflow = AsyncMock(return_value={})
        result = await execute_tool("get_workflow", {"workflow_id": "missing"})
        assert "not found" in result.lower()

    @patch("backend.modules.assistant.tools.n8n")
    async def test_trigger_workflow_success(self, mock_n8n):
        mock_n8n.trigger_workflow = AsyncMock(return_value={
            "success": True, "method": "API", "execution_id": "exec123",
        })
        result = await execute_tool("trigger_workflow", {"workflow_id": "1"})
        assert "triggered successfully" in result
        assert "exec123" in result

    @patch("backend.modules.assistant.tools.n8n")
    async def test_trigger_workflow_failure(self, mock_n8n):
        mock_n8n.trigger_workflow = AsyncMock(return_value={
            "success": False, "error": "No trigger found",
        })
        result = await execute_tool("trigger_workflow", {"workflow_id": "1"})
        assert "Failed" in result

    @patch("backend.modules.assistant.tools.n8n")
    async def test_list_executions(self, mock_n8n):
        mock_n8n.list_executions = AsyncMock(return_value={
            "executions": [
                {"id": "e1", "workflow_name": "WF1", "status": "error", "started_at": "2026-04-09T12:00:00"},
            ],
        })
        result = await execute_tool("list_executions", {"limit": 5})
        assert "WF1" in result
        assert "error" in result

    @patch("backend.modules.assistant.tools.n8n")
    async def test_list_executions_empty(self, mock_n8n):
        mock_n8n.list_executions = AsyncMock(return_value={"executions": []})
        result = await execute_tool("list_executions", {})
        assert "No executions found" in result

    @patch("backend.modules.assistant.tools.n8n")
    async def test_get_execution(self, mock_n8n):
        mock_n8n.get_execution = AsyncMock(return_value={"id": "e1", "status": "error"})
        result = await execute_tool("get_execution", {"execution_id": "e1"})
        parsed = json.loads(result)
        assert parsed["status"] == "error"

    @patch("backend.modules.assistant.tools.n8n")
    async def test_set_workflow_active(self, mock_n8n):
        mock_n8n.set_workflow_active = AsyncMock(return_value={"success": True, "active": True})
        result = await execute_tool("set_workflow_active", {"workflow_id": "1", "active": True})
        assert "activated successfully" in result

    @patch("backend.modules.assistant.tools.n8n")
    async def test_set_workflow_deactivate(self, mock_n8n):
        mock_n8n.set_workflow_active = AsyncMock(return_value={"success": True, "active": False})
        result = await execute_tool("set_workflow_active", {"workflow_id": "1", "active": False})
        assert "deactivated successfully" in result

    @patch("backend.modules.assistant.tools.n8n")
    async def test_import_workflow(self, mock_n8n):
        mock_n8n.import_workflow = AsyncMock(return_value={
            "success": True, "workflow_id": "new1", "name": "New WF",
        })
        result = await execute_tool("import_workflow", {
            "name": "New WF", "nodes": [], "connections": {},
        })
        assert "created successfully" in result
        assert "new1" in result

    async def test_get_recent_errors(self, test_db, tmp_data_dir):
        from backend.config import use_instance
        from backend.modules.errors.collector import store_error
        await store_error({
            "instance_id": "test-instance",
            "workflow_id": "wf1",
            "workflow_name": "Broken WF",
            "node_name": "HTTP Node",
            "error_message": "Connection timeout",
        })
        with use_instance({"id": "test-instance"}):
            result = await execute_tool("get_recent_errors", {"limit": 5})
        assert "Broken WF" in result
        assert "Connection timeout" in result

    async def test_unknown_tool(self):
        result = await execute_tool("nonexistent_tool", {})
        assert "Unknown tool" in result

    @patch("backend.modules.assistant.tools.n8n")
    async def test_tool_exception_handled(self, mock_n8n):
        mock_n8n.list_workflows = AsyncMock(side_effect=Exception("network error"))
        result = await execute_tool("list_workflows", {})
        assert "Tool error" in result
