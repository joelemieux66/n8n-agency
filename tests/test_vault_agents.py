"""Workspace (vault) agents: Code Lab registers them, the fleet catalog shows and
runs them, archiving removes them without deleting anything."""

from __future__ import annotations

import json

import pytest

from backend import config as app_config
from backend.modules.langgraph_agent import registry, vault_agents
from backend.modules.notes import storage

pytestmark = pytest.mark.usefixtures("test_db", "install_admin_client")

GRAPH = '''
def build(llm, tools, checkpointer=None):
    return {"llm": llm, "tools": tools, "checkpointer": checkpointer}


def kickoff(error_id, prompt):
    return f"custom:{prompt}"
'''


async def _register(client, name="My Agent", **extra):
    body = {"name": name, "code": GRAPH, "tagline": "does things", **extra}
    return await client.post("/api/langgraph/agents", json=body)


# ── Register API ─────────────────────────────────────────────────────────────


async def test_register_writes_manifest_and_graph_and_slugs_the_id(client):
    r = await _register(client, "My Agent!")
    assert r.status_code == 200, r.text
    assert r.json()["id"] == "my-agent"
    folder = vault_agents._agents_dir() / "my-agent"
    assert (folder / "graph.py").read_text(encoding="utf-8") == GRAPH
    manifest = json.loads((folder / "agent.json").read_text(encoding="utf-8"))
    assert manifest["id"] == "my-agent"
    assert manifest["framework"] == "langgraph"
    assert manifest["enabled"] is True


async def test_register_rejects_a_syntax_error(client):
    r = await client.post("/api/langgraph/agents", json={"name": "broken", "code": "def build(:\n  pass"})
    assert r.status_code == 400
    assert "syntax" in r.json()["detail"].lower()
    assert not (vault_agents._agents_dir() / "broken").exists()


async def test_register_refuses_to_shadow_a_builtin(client):
    r = await _register(client, "error-triage")
    assert r.status_code == 409


async def test_register_rejects_a_bad_explicit_id(client):
    r = await _register(client, "x", id="../escape")
    assert r.status_code == 400


# ── Catalog ──────────────────────────────────────────────────────────────────


async def test_catalog_lists_workspace_agents_after_builtins(client):
    await _register(client, "Night Watch", framework="pydantic-ai", badges=["custom"])
    cards = (await client.get("/api/langgraph/agents")).json()["agents"]
    ids = [c["id"] for c in cards]
    assert ids[: len(registry.builtin_ids())] == list(registry.builtin_ids()) or ids[0] == registry.DEFAULT_AGENT_ID
    card = next(c for c in cards if c["id"] == "night-watch")
    assert card["source"] == "workspace"
    assert card["builtin"] is False
    assert card["framework"] == "pydantic-ai"
    assert "workspace" in card["badges"] and "custom" in card["badges"]
    builtin = next(c for c in cards if c["id"] == registry.DEFAULT_AGENT_ID)
    assert builtin["builtin"] is True and builtin["source"] == "builtin"


async def test_get_agent_falls_back_to_the_workspace(client):
    await _register(client, "Lookup")
    agent = registry.get_agent("lookup")
    assert agent is not None
    assert agent.source == "workspace"
    assert agent.kickoff(None, "hi") == "custom:hi"
    assert registry.get_agent("nope") is None


async def test_bad_manifest_is_skipped_not_fatal(client):
    await _register(client, "Good")
    bad = vault_agents._agents_dir() / "bad"
    bad.mkdir(parents=True)
    (bad / "agent.json").write_text("{not json", encoding="utf-8")
    ids = [a.id for a in vault_agents.discover()]
    assert ids == ["good"]


async def test_disabled_agent_is_hidden(client):
    await _register(client, "Sleeper")
    path = vault_agents._agents_dir() / "sleeper" / "agent.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["enabled"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    assert "sleeper" not in [a.id for a in registry.all_agents()]


async def test_build_injects_the_resolved_tools(client):
    pytest.importorskip("langchain_core")
    from backend.modules.langgraph_agent import tools_local

    await _register(client, "Toolsy", tools=["list_recent_errors", "workspace_write", "mcp:s1:x", "nope"])
    agent = registry.get_agent("toolsy")
    built = agent.build("LLM", None)
    assert built["llm"] == "LLM"
    assert [t.name for t in built["tools"]] == ["list_recent_errors", "workspace_write"]
    # Empty tools = the read-only default set.
    await _register(client, "Plain")
    names = [t.name for t in registry.get_agent("plain").build(None, None)["tools"]]
    assert names == [t.name for t in tools_local.fleet_tools(False)]
    assert "workspace_write" not in names


# ── Archive ──────────────────────────────────────────────────────────────────


async def test_delete_archives_the_folder_and_drops_it_from_the_catalog(client):
    await _register(client, "Old One")
    r = await client.delete("/api/langgraph/agents/old-one")
    assert r.status_code == 200, r.text
    assert not (vault_agents._agents_dir() / "old-one").exists()
    archived = list((vault_agents._agents_dir() / "_archive").iterdir())
    assert len(archived) == 1 and archived[0].name.startswith("old-one-")
    assert (archived[0] / "graph.py").is_file()
    assert "old-one" not in [a.id for a in registry.all_agents()]


async def test_delete_refuses_builtins_and_unknowns(client):
    assert (await client.delete(f"/api/langgraph/agents/{registry.DEFAULT_AGENT_ID}")).status_code == 400
    assert (await client.delete("/api/langgraph/agents/ghost")).status_code == 404


async def test_delete_refuses_while_a_run_is_live(client, monkeypatch):
    from backend.modules.langgraph_agent import runner

    await _register(client, "Busy")
    monkeypatch.setattr(runner, "is_live", lambda: "run-1")
    assert (await client.delete("/api/langgraph/agents/busy")).status_code == 409


async def test_legacy_notes_agent_is_never_loaded(client):
    old = storage.VAULT_DIR / "agents" / "legacy"
    old.mkdir(parents=True)
    (old / "agent.json").write_text(json.dumps({"name": "Old draft"}))
    (old / "graph.py").write_text(GRAPH)
    assert registry.get_agent("legacy") is None


# ── Tools + status ───────────────────────────────────────────────────────────


async def test_tool_catalog_flags_writes(client):
    tools = (await client.get("/api/langgraph/tools")).json()["tools"]
    if not tools:
        pytest.skip("langgraph extra not installed")
    by_name = {t["name"]: t for t in tools}
    assert by_name["workspace_write"]["write"] is True
    assert by_name["workspace_read"]["write"] is False
    assert "list_recent_errors" in by_name


def test_resolve_tools_semantics():
    pytest.importorskip("langchain_core")
    from backend.modules.langgraph_agent import tools_local

    assert [t.name for t in tools_local.resolve_tools(None)] == [t.name for t in tools_local.fleet_tools(False)]
    assert [t.name for t in tools_local.resolve_tools(["workspace_archive", "mcp:a:b", "zzz"])] == ["workspace_archive"]


async def test_status_reports_the_gate(client, monkeypatch):
    monkeypatch.setattr(app_config.settings, "agd_agents_enabled", False)
    body = (await client.get("/api/langgraph/status")).json()
    assert body["agents_enabled"] is False
    assert isinstance(body["langgraph_installed"], bool)
    assert (await client.get("/api/status")).json()["agents_enabled"] is False
    monkeypatch.setattr(app_config.settings, "agd_agents_enabled", True)
    assert app_config.agents_enabled() is True
    monkeypatch.setattr(app_config.settings, "agd_agents_enabled", None)
    assert app_config.agents_enabled() == body["langgraph_installed"]


# ── Per-surface jobs ─────────────────────────────────────────────────────────


async def test_assistant_config_exposes_jobs(client):
    cfg = (await client.get("/api/assistant/config")).json()
    assert set(cfg["jobs"]) == {"codelab", "triage", "assistant"}
    assert cfg["job_labels"]["codelab"] == "Code Lab"
    assert set(cfg["instruction_defaults"]) == {"codelab", "triage", "assistant"}
    assert cfg["jobs"]["codelab"]["instructions"] == cfg["instruction_defaults"]["codelab"]
    assert cfg["key_status"]["ollama"] is True


async def test_jobs_endpoint_merges_partial_payloads(client):
    r = await client.post("/api/assistant/jobs", json={"jobs": {"codelab": {"instructions": "Be terse."}}})
    assert r.status_code == 200, r.text
    cfg = (await client.get("/api/assistant/config")).json()
    assert cfg["jobs"]["codelab"]["instructions"] == "Be terse."
    assert cfg["jobs"]["triage"]["instructions"] == cfg["instruction_defaults"]["triage"]
    # A second partial save leaves codelab alone.
    await client.post("/api/assistant/jobs", json={"jobs": {"assistant": {"provider": "ollama", "model": "llama3"}}})
    cfg = (await client.get("/api/assistant/config")).json()
    assert cfg["jobs"]["codelab"]["instructions"] == "Be terse."
    assert cfg["jobs"]["assistant"]["provider"] == "ollama"
    assert cfg["jobs"]["assistant"]["model"] == "llama3"
