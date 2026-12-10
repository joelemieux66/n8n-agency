"""The LangGraph fleet gets the workspace tools: reads for every tool-loop agent,
writes only behind the AgentDef workspace_write flag."""

from __future__ import annotations

import pytest

pytest.importorskip("langchain_core")

from backend.modules.langgraph_agent import registry, tools_local  # noqa: E402
from backend.modules.notes import storage  # noqa: E402

pytestmark = pytest.mark.usefixtures("test_db")


def test_flag_defaults_off_and_is_exposed_on_the_card():
    defs = [a for a in vars(registry).values() if isinstance(a, registry.AgentDef)]
    assert defs and all("workspace_write" in a.card() for a in defs)
    assert registry.ERROR_TRIAGE.workspace_write is False
    assert registry.ERROR_TRIAGE.card()["workspace_write"] is False


def test_fleet_tools_gate_writes_on_the_flag():
    names = lambda ts: [t.name for t in ts]  # noqa: E731
    ro = names(tools_local.fleet_tools(False))
    rw = names(tools_local.fleet_tools(True))
    assert {"workspace_list", "workspace_read", "workspace_search"} <= set(ro)
    assert not {"workspace_write", "workspace_append", "workspace_archive"} & set(ro)
    assert {"workspace_write", "workspace_append", "workspace_archive"} <= set(rw)
    assert "list_recent_errors" in ro and "list_recent_errors" in rw


async def test_wrappers_write_and_read_the_vault():
    out = await tools_local.workspace_write.ainvoke({"path": "agent/triage/e-7.md", "content": "# e-7\nroot cause"})
    assert out.startswith("Wrote agent/triage/e-7.md")
    assert (storage.VAULT_DIR / "agent" / "triage" / "e-7.md").is_file()
    assert "root cause" in await tools_local.workspace_read.ainvoke({"path": "agent/triage/e-7.md"})
    assert "agent/triage/e-7.md" in await tools_local.workspace_list.ainvoke({"path": "agent/"})
    assert "agent/triage/e-7.md" in await tools_local.workspace_search.ainvoke({"query": "root cause"})
    assert "Invalid path" in await tools_local.workspace_write.ainvoke({"path": "../x.md", "content": "x"})


def test_error_triage_binds_writes_only_when_flagged(monkeypatch):
    """Acceptance: error-triage can save a triage note only with workspace_write on."""
    captured: dict = {}

    def fake_build_graph(llm, tools, checkpointer=None):
        captured["tools"] = [t.name for t in tools]
        return object()

    import backend.modules.langgraph_agent.agent.graph as graph_mod

    monkeypatch.setattr(graph_mod, "build_graph", fake_build_graph)
    registry.ERROR_TRIAGE.build(None)
    assert "workspace_read" in captured["tools"] and "workspace_write" not in captured["tools"]
    import dataclasses

    monkeypatch.setattr(registry, "ERROR_TRIAGE", dataclasses.replace(registry.ERROR_TRIAGE, workspace_write=True))
    registry.ERROR_TRIAGE.build(None)
    assert "workspace_write" in captured["tools"]
