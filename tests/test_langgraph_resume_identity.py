"""HITL resume carries the reviewer as `by`, derived server-side (never client-asserted)."""

import asyncio
import importlib


def _stub_runner(monkeypatch, seen):
    lg_router = importlib.import_module("backend.modules.langgraph_agent.router")

    async def fake_resume(run_id, decision):
        seen.update(decision)

    monkeypatch.setattr(lg_router.runner, "is_paused", lambda run_id: True)
    monkeypatch.setattr(lg_router.runner, "is_live", lambda: None)
    monkeypatch.setattr(lg_router.runner, "resume", fake_resume)


async def test_resume_by_is_the_edge_identity(client, monkeypatch):
    seen = {}
    _stub_runner(monkeypatch, seen)
    from backend.config import settings
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_edge_admins", "reviewer@example.com")
    r = await client.post("/api/langgraph/runs/r1/resume", json={"action": "approve", "by": "spoofed"},
                          headers={"Cf-Access-Authenticated-User-Email": "reviewer@example.com"})
    assert r.status_code == 200
    await asyncio.sleep(0)
    assert seen["by"] == "reviewer@example.com"
    assert seen["approver"] == "reviewer@example.com"


async def test_resume_without_identity_has_no_by(client, monkeypatch):
    seen = {}
    _stub_runner(monkeypatch, seen)
    r = await client.post("/api/langgraph/runs/r1/resume", json={"action": "approve", "by": "spoofed"})
    assert r.status_code == 403
    await asyncio.sleep(0)
    assert "by" not in seen and "approver" not in seen
