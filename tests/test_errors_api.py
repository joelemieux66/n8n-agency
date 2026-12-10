"""Tests for the errors module — webhook, listing, clearing."""



class TestErrorWebhook:
    """Test POST /api/errors/webhook."""

    async def test_receive_error(self, client, sample_error):
        resp = await client.post("/api/errors/webhook", json=sample_error)
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert "error_id" in data
        assert isinstance(data["error_id"], int)

    async def test_receive_error_minimal(self, client):
        resp = await client.post("/api/errors/webhook", json={})
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True

    async def test_receive_error_defaults(self, client):
        resp = await client.post("/api/errors/webhook", json={"error_message": "custom err"})
        assert resp.status_code == 200


class TestErrorListing:
    """Test GET /api/errors."""

    async def test_list_errors_empty(self, client):
        resp = await client.get("/api/errors")
        assert resp.status_code == 200
        data = resp.json()
        assert data["errors"] == []
        assert data["count_24h"] == 0

    async def test_list_errors_after_insert(self, client, sample_error):
        await client.post("/api/errors/webhook", json=sample_error)
        resp = await client.get("/api/errors")
        data = resp.json()
        assert len(data["errors"]) == 1
        assert data["errors"][0]["workflow_name"] == "Test Workflow"
        assert data["count_24h"] == 1

    async def test_list_errors_with_limit(self, client, sample_error):
        for i in range(5):
            await client.post("/api/errors/webhook", json={**sample_error, "error_message": f"Error {i}"})
        resp = await client.get("/api/errors", params={"limit": 2})
        data = resp.json()
        assert len(data["errors"]) == 2

    async def test_list_errors_with_offset(self, client, sample_error):
        for i in range(5):
            await client.post("/api/errors/webhook", json={**sample_error, "error_message": f"Error {i}"})
        resp = await client.get("/api/errors", params={"limit": 2, "offset": 3})
        data = resp.json()
        assert len(data["errors"]) == 2

    async def test_list_errors_filter_workflow(self, client):
        await client.post("/api/errors/webhook", json={"workflow_id": "wf_a", "error_message": "a"})
        await client.post("/api/errors/webhook", json={"workflow_id": "wf_b", "error_message": "b"})
        resp = await client.get("/api/errors", params={"workflow_id": "wf_a"})
        data = resp.json()
        assert len(data["errors"]) == 1
        assert data["errors"][0]["workflow_id"] == "wf_a"


class TestErrorClearing:
    """Test DELETE /api/errors."""

    async def test_clear_all_errors(self, client, sample_error):
        for _ in range(3):
            await client.post("/api/errors/webhook", json=sample_error)
        resp = await client.delete("/api/errors")
        assert resp.status_code == 200
        assert resp.json()["deleted"] == 3

        # Verify empty
        resp = await client.get("/api/errors")
        assert resp.json()["errors"] == []

    async def test_clear_no_errors(self, client):
        resp = await client.delete("/api/errors")
        assert resp.status_code == 200
        assert resp.json()["deleted"] == 0
