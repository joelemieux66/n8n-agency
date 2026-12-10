"""POST /api/agents/workflows/{id}/run on the Vault subprocess path.

The caller's prompt and session id must reach the subprocess, and a failed
spawn must be logged rather than swallowed.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.modules.agents.router import router


class _FakeAgent:
    deps_type = None


# Stands in for the workflow module so no real pydantic-ai Agent is built.
_fake_importlib = SimpleNamespace(import_module=lambda _path: SimpleNamespace(create_agent=_FakeAgent))


@pytest.fixture()
def vault_on(monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "vault_proxy_url", "http://vault:14321")
    monkeypatch.setattr(settings, "agd_require_auth", False)
    monkeypatch.setattr(settings, "agd_admin_token", "fixture-fleet-admin")


async def _post(payload: dict):
    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        c.headers["Authorization"] = "Bearer fixture-fleet-admin"
        return await c.post("/api/agents/workflows/health-check/run", json=payload)


async def _drain() -> None:
    # Let the fire-and-forget task run to completion on this loop.
    for _ in range(5):
        await asyncio.sleep(0)


async def test_subprocess_receives_prompt_and_session(vault_on):
    run = AsyncMock(return_value={})
    with (
        patch("backend.modules.agents.router.importlib", _fake_importlib),
        patch("backend.modules.agents.subprocess_runner.run", run),
    ):
        resp = await _post({"prompt": "custom prompt", "session_id": "sess-42"})
        await _drain()

    assert resp.status_code == 200, resp.text
    run.assert_awaited_once()
    env = run.await_args.kwargs["extra_env"]
    assert env["AGD_HEALTH_PROMPT"] == "custom prompt"
    assert env["AGD_AGENT_SESSION_ID"] == "sess-42"


async def test_subprocess_default_prompt_and_session(vault_on):
    run = AsyncMock(return_value={})
    with (
        patch("backend.modules.agents.router.importlib", _fake_importlib),
        patch("backend.modules.agents.subprocess_runner.run", run),
    ):
        await _post({})
        await _drain()

    env = run.await_args.kwargs["extra_env"]
    assert env["AGD_HEALTH_PROMPT"].startswith("Check the health")
    assert env["AGD_AGENT_SESSION_ID"] == "workflow:health-check"


async def test_subprocess_failure_is_logged(vault_on, caplog):
    run = AsyncMock(side_effect=RuntimeError("vault down"))
    with (
        patch("backend.modules.agents.router.importlib", _fake_importlib),
        patch("backend.modules.agents.subprocess_runner.run", run),
        caplog.at_level(logging.ERROR, logger="backend.modules.agents.router"),
    ):
        resp = await _post({})
        await _drain()

    assert resp.status_code == 200
    messages = [r.getMessage() for r in caplog.records]
    assert any("subprocess workflow health-check failed" in m and "vault down" in m for m in messages)
