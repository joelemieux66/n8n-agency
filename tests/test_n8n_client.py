"""Tests for backend.modules.n8n_proxy.client — mocked HTTP calls to n8n API."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from backend.modules.n8n_proxy.client import (
    _detect_trigger_type,
    _extract_webhook_path,
    import_workflow,
    list_workflows,
    set_workflow_active,
    test_connection,
)
from backend.modules.n8n_proxy.client import (
    test_connection_with as n8n_test_connection_with,
)

# ── Helper to build mock httpx responses ────────────────────────────────────


def _mock_response(status_code=200, json_data=None, text=""):
    resp = httpx.Response(
        status_code=status_code,
        json=json_data,
        request=httpx.Request("GET", "http://test"),
    )
    return resp


def _mock_transport(responses: list[httpx.Response]):
    """Return an AsyncMock that yields responses in order."""
    call_count = {"n": 0}
    original_responses = responses

    class MockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            idx = min(call_count["n"], len(original_responses) - 1)
            call_count["n"] += 1
            r = original_responses[idx]
            return r

    return MockTransport()


# ── Pure function tests ─────────────────────────────────────────────────────


class TestExtractWebhookPath:
    def test_extracts_webhook_path(self):
        workflow = {
            "nodes": [
                {"type": "n8n-nodes-base.webhook", "parameters": {"path": "my-hook"}},
            ]
        }
        assert _extract_webhook_path(workflow) == "my-hook"

    def test_no_webhook_returns_none(self):
        workflow = {"nodes": [{"type": "n8n-nodes-base.manualTrigger", "parameters": {}}]}
        assert _extract_webhook_path(workflow) is None

    def test_empty_nodes(self):
        assert _extract_webhook_path({"nodes": []}) is None
        assert _extract_webhook_path({}) is None


class TestDetectTriggerType:
    def test_schedule(self):
        assert _detect_trigger_type({"nodes": [{"type": "n8n-nodes-base.scheduleTrigger"}]}) == "schedule"

    def test_webhook(self):
        assert _detect_trigger_type({"nodes": [{"type": "n8n-nodes-base.webhook"}]}) == "webhook"

    def test_manual(self):
        assert _detect_trigger_type({"nodes": [{"type": "n8n-nodes-base.manualTrigger"}]}) == "manual"

    def test_error(self):
        assert _detect_trigger_type({"nodes": [{"type": "n8n-nodes-base.errorTrigger"}]}) == "error"

    def test_cron(self):
        assert _detect_trigger_type({"nodes": [{"type": "n8n-nodes-base.cron"}]}) == "schedule"

    def test_unknown(self):
        assert _detect_trigger_type({"nodes": [{"type": "n8n-nodes-base.httpRequest"}]}) == "unknown"

    def test_empty(self):
        assert _detect_trigger_type({"nodes": []}) == "unknown"
        assert _detect_trigger_type({}) == "unknown"


# ── Mocked API tests ───────────────────────────────────────────────────────


@pytest.fixture()
def mock_n8n_config():
    """Patch config to return test n8n URL and API key."""
    with patch("backend.modules.n8n_proxy.client.get_n8n_url", return_value="http://n8n-test:5678"), \
         patch("backend.modules.n8n_proxy.client.get_n8n_api_key", return_value="test-key"):
        yield


class TestTestConnection:
    async def test_connected(self, mock_n8n_config):
        mock_resp = _mock_response(200, {"data": [{"id": "1"}]})
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.get.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await test_connection()
            assert result["connected"] is True

    async def test_connection_failed(self, mock_n8n_config):
        mock_resp = _mock_response(200, {"error": "unauthorized"})
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.get.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await test_connection()
            assert result["connected"] is False


class TestN8nConnectionWith:
    async def test_with_valid_creds(self):
        mock_resp = _mock_response(200, {"data": []})
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.get.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await n8n_test_connection_with("http://test:5678", "key123")
            assert result["connected"] is True

    async def test_with_http_error(self):
        mock_resp = _mock_response(401, {})
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.get.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await n8n_test_connection_with("http://test:5678", "bad-key")
            assert result["connected"] is False

    async def test_with_network_error(self):
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.get.side_effect = httpx.ConnectError("refused")
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await n8n_test_connection_with("http://dead:5678", "key")
            assert result["connected"] is False


class TestListWorkflows:
    async def test_list_workflows(self, mock_n8n_config):
        api_data = {
            "data": [
                {
                    "id": "wf1",
                    "name": "My Workflow",
                    "active": True,
                    "nodes": [{"type": "n8n-nodes-base.webhook", "parameters": {"path": "hook"}}],
                    "createdAt": "2026-01-01",
                    "updatedAt": "2026-04-01",
                    "tags": [{"name": "production"}],
                },
            ],
            "nextCursor": "",
        }
        mock_resp = _mock_response(200, api_data)
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.get.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await list_workflows()
            assert len(result["workflows"]) == 1
            wf = result["workflows"][0]
            assert wf["name"] == "My Workflow"
            assert wf["active"] is True
            assert wf["trigger_type"] == "webhook"
            assert "production" in wf["tags"]

    async def test_name_filter(self, mock_n8n_config):
        api_data = {
            "data": [
                {"id": "1", "name": "Error Handler", "active": True, "nodes": []},
                {"id": "2", "name": "Daily Sync", "active": False, "nodes": []},
            ],
        }
        mock_resp = _mock_response(200, api_data)
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.get.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await list_workflows(name_contains="error")
            assert len(result["workflows"]) == 1
            assert result["workflows"][0]["name"] == "Error Handler"

    async def test_empty_result(self, mock_n8n_config):
        mock_resp = _mock_response(200, {"data": []})
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.get.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await list_workflows()
            assert result["workflows"] == []


class TestSetWorkflowActive:
    async def test_activate(self, mock_n8n_config):
        mock_resp = _mock_response(200, {})
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.post.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await set_workflow_active("wf1", True)
            assert result["success"] is True
            assert result["active"] is True

    async def test_deactivate(self, mock_n8n_config):
        mock_resp = _mock_response(204, None)
        mock_resp._content = b""
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.post.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await set_workflow_active("wf1", False)
            assert result["success"] is True


class TestImportWorkflow:
    async def test_import_success(self, mock_n8n_config):
        mock_resp = _mock_response(200, {"id": "new_wf", "name": "Imported WF"})
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.post.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await import_workflow({"name": "Imported WF", "nodes": [], "connections": {}})
            assert result["success"] is True
            assert result["workflow_id"] == "new_wf"

    async def test_import_strips_readonly_fields(self, mock_n8n_config):
        mock_resp = _mock_response(200, {"id": "x", "name": "Test"})
        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = AsyncMock()
            instance.post.return_value = mock_resp
            mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=instance)
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            data = {"id": "old", "name": "Test", "createdAt": "x", "updatedAt": "y", "nodes": [], "connections": {}}
            result = await import_workflow(data)
            assert result["success"] is True
            # Verify the posted body doesn't contain stripped fields
            call_args = instance.post.call_args
            posted_json = call_args.kwargs.get("json", call_args[1].get("json", {}))
            assert "id" not in posted_json
            assert "createdAt" not in posted_json
