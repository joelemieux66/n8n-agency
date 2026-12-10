"""Machine-ingest webhook guard: AGD_WEBHOOK_TOKEN, the AGD_OPEN_INGEST opt-out and the per-IP rate limit."""

import pytest

from backend import webhook_guard
from backend.config import settings


@pytest.fixture(autouse=True)
def _fresh_limiter(monkeypatch):
    monkeypatch.setattr(webhook_guard, "_limiter", None)
    monkeypatch.setattr(webhook_guard, "_limiter_rate", None)


@pytest.mark.parametrize("path", ["/api/errors/webhook", "/api/messages/webhook"])
async def test_open_when_no_token_and_open_ingest_is_on(client, monkeypatch, path):
    monkeypatch.setattr(settings, "agd_webhook_token", "")
    monkeypatch.setattr(settings, "agd_open_ingest", True)
    assert (await client.post(path, json={})).status_code != 401


@pytest.mark.parametrize("auth_mode", ["", "edge", "local"])
@pytest.mark.parametrize("path", ["/api/errors/webhook", "/api/messages/webhook"])
async def test_refused_when_no_token_is_configured(client, monkeypatch, path, auth_mode):
    from backend.auth import mode

    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", auth_mode)
    monkeypatch.setattr(settings, "agd_webhook_token", "")
    monkeypatch.setattr(settings, "agd_open_ingest", False)
    r = await client.post(path, json={})
    assert r.status_code == 401 and r.json()["detail"] == "Invalid or missing webhook token"
    # Nothing a caller sends opens it.
    assert (await client.post(path, json={}, headers={"X-AGD-Webhook-Token": ""})).status_code == 401
    assert (await client.post(path, json={}, headers={"Authorization": "Bearer anything"})).status_code == 401


async def test_refusal_stores_nothing(client, test_db, monkeypatch):
    monkeypatch.setattr(settings, "agd_webhook_token", "")
    monkeypatch.setattr(settings, "agd_open_ingest", False)
    assert (await client.post("/api/errors/webhook", json={"error_message": "x"})).status_code == 401
    assert (await client.post("/api/messages/webhook", json={"title": "x"})).status_code == 401
    assert await test_db.fetch("SELECT 1 FROM errors") == []
    assert await test_db.fetch("SELECT 1 FROM messages") == []


async def test_open_ingest_never_applies_in_cloud_mode(client, monkeypatch):
    from backend.auth import mode

    mode.reset_warnings()
    monkeypatch.setattr(settings, "agd_auth_mode", "cloud")
    monkeypatch.setattr(settings, "agd_webhook_token", "")
    monkeypatch.setattr(settings, "agd_open_ingest", True)
    assert (await client.post("/api/errors/webhook", json={})).status_code == 401


async def test_install_token_works_with_open_ingest_off(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_webhook_token", "hook-token")
    monkeypatch.setattr(settings, "agd_open_ingest", False)
    r = await client.post("/api/errors/webhook", json={}, headers={"X-AGD-Webhook-Token": "hook-token"})
    assert r.status_code == 200
    assert (await client.post("/api/errors/webhook", json={})).status_code == 401


@pytest.mark.parametrize("path", ["/api/errors/webhook", "/api/messages/webhook"])
async def test_blocked_without_token(client, monkeypatch, path):
    monkeypatch.setattr(settings, "agd_webhook_token", "hook-token")
    r = await client.post(path, json={})
    assert r.status_code == 401 and r.json()["detail"] == "Invalid or missing webhook token"
    assert (await client.post(path, json={}, headers={"X-AGD-Webhook-Token": "wrong"})).status_code == 401


async def test_accepts_bearer_and_header_token(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_webhook_token", "hook-token")
    r1 = await client.post("/api/errors/webhook", json={}, headers={"Authorization": "Bearer hook-token"})
    r2 = await client.post("/api/errors/webhook", json={}, headers={"X-AGD-Webhook-Token": "hook-token"})
    assert r1.status_code == 200 and r2.status_code == 200


async def test_rate_limited(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_webhook_token", "")
    monkeypatch.setattr(settings, "agd_open_ingest", True)
    monkeypatch.setattr(settings, "agd_ingest_rate", 2)
    codes = [(await client.post("/api/messages/webhook", json={"title": "t"})).status_code for _ in range(5)]
    assert 429 in codes


async def test_handler_status_and_template(client, monkeypatch):
    import sys

    errors_router = sys.modules["backend.modules.errors.router"]
    monkeypatch.setattr(errors_router, "is_configured", lambda: False)
    assert (await client.get("/api/errors/handler-status")).json() == {"configured": False, "installed": False}
    wf = (await client.get("/api/errors/handler-template?dashboard_url=http://10.0.0.5:3100")).json()
    http = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.httpRequest")
    assert "http://10.0.0.5:3100" in http["parameters"]["url"]
