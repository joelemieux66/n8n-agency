"""Tests for GET /api/status — main app health endpoint."""



class TestStatusEndpoint:
    """Test the main status endpoint."""

    async def test_status_unconfigured(self, client):
        resp = await client.get("/api/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["configured"] is False
        assert data["version"] == "0.1.0"
        assert "websocket_clients" in data

    async def test_status_configured(self, client, tmp_data_dir, sample_instance):
        from backend.config import add_instance
        add_instance(sample_instance.copy())

        resp = await client.get("/api/status")
        data = resp.json()
        assert data["configured"] is True
        assert data["active_instance"]["name"] == "test-n8n"

    async def test_status_includes_theme(self, client):
        resp = await client.get("/api/status")
        data = resp.json()
        assert "theme" in data
