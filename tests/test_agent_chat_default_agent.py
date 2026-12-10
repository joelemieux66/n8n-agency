"""The Slack surface and the investigate route run a fleet agent that exists."""

import asyncio
from unittest.mock import AsyncMock

from backend.modules.agent_chat import app as chat_app
from backend.modules.agent_chat import approvers, runs
from backend.modules.langgraph_agent import registry


def test_default_agent_is_the_fleet_default(monkeypatch):
    monkeypatch.delenv("AGENT_CHAT_DEFAULT_AGENT", raising=False)
    assert chat_app.default_agent() == registry.DEFAULT_AGENT_ID
    assert registry.get_agent(chat_app.default_agent()) is not None


def test_default_agent_follows_the_setting(monkeypatch):
    monkeypatch.setenv("AGENT_CHAT_DEFAULT_AGENT", "health-reporter")
    assert chat_app.default_agent() == "health-reporter"


def test_the_removed_infra_agent_is_not_registered():
    assert registry.get_agent("infra-bus") is None


def test_only_the_admin_resolves_to_an_approver(monkeypatch):
    monkeypatch.setenv("AGENT_CHAT_ADMIN_SLACK_ID", "U1")
    assert approvers.resolve("U1", "a@example.com") == {"approver": "a@example.com"}
    assert approvers.resolve("U2") is None


async def test_the_removed_approver_map_grants_nothing(monkeypatch):
    """#69 review 8: AGENT_CHAT_APPROVERS is not read; AGENT_CHAT_ADMIN_SLACK_ID alone decides a paused run."""
    from backend.modules.langgraph_agent import runner

    monkeypatch.setenv("AGENT_CHAT_ADMIN_SLACK_ID", "U1")
    monkeypatch.setenv("AGENT_CHAT_APPROVERS", '{"U2": {"email": "b@example.com", "roles": ["admin"]}}')
    monkeypatch.setattr(runner, "is_paused", lambda run_id: True)
    resume = AsyncMock()
    monkeypatch.setattr(runner, "resume", resume)
    for action in ("approve", "reject"):
        ok, why = await runs.decide("run-1", action, "U2", "b", "b@example.com", object())
        assert (ok, why) == (False, "Installation Slack administrator required.")
    assert resume.await_count == 0
    ok, why = await runs.decide("run-1", "approve", "U1", "a", "a@example.com", object())
    await asyncio.sleep(0)
    assert (ok, why) == (True, None)
    resume.assert_awaited_once_with("run-1", {"action": "approve", "approver": "a@example.com"})


async def test_investigate_runs_the_default_agent(client, monkeypatch):
    monkeypatch.setenv("AGENT_CHAT_INVESTIGATE_TOKEN", "t0ken")
    monkeypatch.delenv("AGENT_CHAT_DEFAULT_AGENT", raising=False)
    invoke = AsyncMock()
    monkeypatch.setattr(runs, "invoke", invoke)
    monkeypatch.setattr(chat_app, "get_client", lambda: object())
    r = await client.post("/api/agent_chat/investigate", json={"alert": "disk full", "channel": "C1"},
                          headers={"Authorization": "Bearer t0ken"})
    assert r.status_code == 202
    await asyncio.sleep(0)
    assert invoke.await_args.args[0] == registry.DEFAULT_AGENT_ID
    assert invoke.await_args.args[3] == "C1"
