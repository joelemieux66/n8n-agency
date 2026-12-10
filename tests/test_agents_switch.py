"""AGD_AGENTS_ENABLED switches the agent routes off on the server, not only in the UI (issue #18)."""

from __future__ import annotations

import pytest

from backend import config as app_config


@pytest.fixture(autouse=True)
def _agent_files_in_tmp(tmp_path, monkeypatch):
    from backend.modules.agents import builder

    monkeypatch.setattr(builder, "AGENTS_DIR", tmp_path / "agents")


GATED = [
    ("GET", "/api/agents/builder/templates", None),
    ("GET", "/api/agents/builder/files", None),
    ("GET", "/api/agents/builder/files/sample.py", None),
    ("POST", "/api/agents/builder/files/sample.py", {"code": "print(1)"}),
    ("DELETE", "/api/agents/builder/files/sample.py", None),
    ("POST", "/api/agents/builder/assist", {"code": "x = 1", "question": "why"}),
    ("POST", "/api/langgraph/agents", {"id": "sample", "name": "Sample", "code": "def build(llm, tools): ..."}),
    ("GET", "/api/langgraph/agents/error-triage/graph", None),
    ("POST", "/api/langgraph/triage", {"agent_id": "error-triage", "prompt": "hello"}),
    ("POST", "/api/langgraph/runs/abc/resume", {"decision": "approve"}),
]


@pytest.mark.parametrize("method,path,body", GATED)
async def test_agent_routes_answer_404_when_agents_are_off(install_admin_client, monkeypatch, method, path, body):
    monkeypatch.setattr(app_config.settings, "agd_agents_enabled", False)
    resp = await install_admin_client.request(method, path, json=body)
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "agents_disabled"


@pytest.mark.parametrize("method,path,body", GATED)
async def test_agent_routes_pass_the_switch_when_agents_are_on(install_admin_client, monkeypatch, method, path, body):
    monkeypatch.setattr(app_config.settings, "agd_agents_enabled", True)
    resp = await install_admin_client.request(method, path, json=body)
    assert not (resp.status_code == 404 and resp.json().get("detail") == "agents_disabled"), resp.text


async def test_unset_follows_the_langgraph_extra(install_admin_client, monkeypatch):
    monkeypatch.setattr(app_config.settings, "agd_agents_enabled", None)
    resp = await install_admin_client.get("/api/agents/builder/templates")
    assert (resp.status_code == 200) == app_config.agents_enabled()


async def test_the_role_check_comes_before_the_switch(client, monkeypatch):
    """A caller who is not an installation administrator learns nothing about the switch."""
    monkeypatch.setattr(app_config.settings, "agd_agents_enabled", False)
    resp = await client.post("/api/langgraph/triage", json={"agent_id": "error-triage", "prompt": "hello"})
    assert resp.status_code in (401, 403)


async def test_the_retired_run_route_stays_410(install_admin_client, monkeypatch):
    monkeypatch.setattr(app_config.settings, "agd_agents_enabled", False)
    assert (await install_admin_client.post("/api/agents/builder/run", json={"code": "x"})).status_code == 410


async def test_public_api_run_start_is_switched_off_too(monkeypatch):
    from fastapi import HTTPException

    from backend.auth_gate import require_agents_enabled

    monkeypatch.setattr(app_config.settings, "agd_agents_enabled", False)
    with pytest.raises(HTTPException) as err:
        require_agents_enabled()
    assert err.value.status_code == 404
    from backend.modules.public_api import router as public_router

    route = next(r for r in public_router.router.routes if r.path.endswith("/agents/{agent_id}/runs"))
    assert any(d.dependency is require_agents_enabled for d in route.dependencies)
