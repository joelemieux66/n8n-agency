"""LangGraph fleet: catalog shape, the error-triage graph, and the Errors-view path.

The graph tests run only when the optional `langgraph` extra is installed; the
catalog, storage, and route tests run everywhere.
"""

from __future__ import annotations

import importlib

import pytest

REPORT = {
    "severity": 6,
    "category": "config",
    "summary": "The HTTP Request node posts to an endpoint that now returns 404. Orders stop syncing.",
    "diagnoses": [
        {
            "workflow_id": "wf1",
            "workflow_name": "Order Sync",
            "node_name": "HTTP Request",
            "root_cause": "The URL parameter still points at the retired /v1/orders path.",
            "fix": "Set the HTTP Request node URL to https://api.example.com/v2/orders.",
            "confidence": 0.85,
        }
    ],
    "needs_human": False,
    "suggested_actions": ["Update the URL parameter.", "Re-run the last failed execution."],
    "recurring": "4 times in last 24h",
}


# ── Catalog ─────────────────────────────────────────────────────────────────


def test_registry_is_the_curated_fleet():
    from backend.modules.langgraph_agent import registry

    fleet = [
        "error-triage",
        "health-reporter",
        "workflow-auditor",
        "remediator",
        "incident-pipeline",
        "autonomous-incident-pipeline",
    ]
    # Workspace agents are listed after the built-ins, so check the curated six lead the catalog.
    ids = [a.id for a in registry.all_agents()]
    assert ids[: len(fleet)] == fleet
    assert not {"ops-triage", "fix-proposer", "lab-notes", "social-poster", "blog-writer", "geo-auditor"} & set(ids)
    assert registry.DEFAULT_AGENT_ID == "error-triage"
    for a in registry.all_agents():
        assert a.tagline and a.description, a.id
        if a.id in fleet:
            assert a.max_tokens_env == "LANGGRAPH_MAX_TOKENS"


def test_nothing_imports_the_archived_agents():
    import pkgutil

    import backend.modules.langgraph_agent.agent as pkg

    names = {m.name for m in pkgutil.iter_modules(pkg.__path__)}
    assert not names & {"labnotes", "social", "blog_writer", "geo", "graph_hitl"}


# ── Report schema + renderer ────────────────────────────────────────────────


def test_report_renders_markdown_with_fix_and_steps():
    from backend.modules.langgraph_agent.agent.report import TriageReport, render_report_md

    rep = TriageReport.model_validate(REPORT)
    md = render_report_md(rep)
    assert md.startswith("## Triage: Order Sync")
    assert "6/10 · config" in md
    assert "Order Sync / HTTP Request" in md
    assert "Fix: Set the HTTP Request node URL" in md
    assert "1. Update the URL parameter." in md
    assert "4 times in last 24h" in md


def test_report_schema_matches_the_errors_view_contract():
    """Field names the Errors view renders (renderTriageReport) must stay stable."""
    from backend.modules.langgraph_agent.agent.report import TriageReport

    fields = set(TriageReport.model_fields)
    assert {"severity", "category", "summary", "diagnoses", "needs_human", "suggested_actions"} <= fields
    with pytest.raises(ValueError):
        TriageReport.model_validate({**REPORT, "severity": 11})
    with pytest.raises(ValueError):
        TriageReport.model_validate({**REPORT, "category": "mystery"})


# ── The graph (needs the langgraph extra) ───────────────────────────────────


class _FakeStructured:
    def __init__(self, result):
        self._result = result

    async def ainvoke(self, messages):
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _FakeLLM:
    """Duck-typed chat model: scripted AI turns, then a scripted structured report."""

    def __init__(self, turns, report):
        self._turns = list(turns)
        self._report = report
        self.tools = None

    def bind_tools(self, tools):
        self.tools = tools
        return self

    async def ainvoke(self, messages):
        return self._turns.pop(0)

    def with_structured_output(self, schema):
        return _FakeStructured(self._report)


def _graph_bits():
    pytest.importorskip("langgraph")
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.tools import tool

    from backend.modules.langgraph_agent.agent.graph import build_graph
    from backend.modules.langgraph_agent.agent.report import TriageReport

    calls = []

    @tool
    async def get_execution(execution_id: str) -> dict:
        """Fetch an execution."""
        calls.append(("get_execution", execution_id))
        return {"id": execution_id, "status": "error", "workflow_id": "wf1"}

    return AIMessage, HumanMessage, build_graph, TriageReport, get_execution, calls


async def test_graph_investigates_then_writes_structured_report():
    AIMessage, HumanMessage, build_graph, TriageReport, get_execution, calls = _graph_bits()
    turns = [
        AIMessage(content="", tool_calls=[{"name": "get_execution", "args": {"execution_id": "42"}, "id": "c1"}]),
        AIMessage(content="## Triage: Order Sync - 404 from HTTP Request"),
    ]
    llm = _FakeLLM(turns, TriageReport.model_validate(REPORT))
    graph = build_graph(llm, [get_execution])

    state = {"messages": [HumanMessage(content="Triage n8n execution 42.")], "triage_target": "exec:42"}
    final = await graph.ainvoke(state)

    assert calls == [("get_execution", "42")]
    assert final["report"]["severity"] == 6
    assert final["report"]["diagnoses"][0]["fix"].startswith("Set the HTTP Request node URL")
    assert final["messages"][-1].content.startswith("## Triage: Order Sync")


async def test_graph_keeps_prose_when_structuring_fails():
    AIMessage, HumanMessage, build_graph, TriageReport, get_execution, calls = _graph_bits()
    llm = _FakeLLM([AIMessage(content="## Triage: prose only")], RuntimeError("no structured output"))
    graph = build_graph(llm, [get_execution])

    state = {"messages": [HumanMessage(content="Triage the latest error.")], "triage_target": "latest"}
    final = await graph.ainvoke(state)

    assert final["report"] is None
    assert final["messages"][-1].content == "## Triage: prose only"


async def test_graph_topology_has_report_node():
    _, _, build_graph, _, get_execution, _ = _graph_bits()
    llm = _FakeLLM([], None)
    g = build_graph(llm, [get_execution]).get_graph()
    assert {"agent", "tools", "report"} <= set(g.nodes)


# ── Runner drive loop picks the report off the state channel ────────────────


async def test_drive_captures_report_channel():
    pytest.importorskip("langgraph")
    from langchain_core.messages import AIMessage, ToolMessage

    from backend.modules.langgraph_agent import runner

    class _Stream:
        def __init__(self, updates):
            self._it = iter(updates)

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self._it)
            except StopIteration:
                raise StopAsyncIteration

        async def aclose(self):
            pass

    class _Graph:
        def astream(self, inp, config, stream_mode):
            return _Stream([
                {"agent": {"messages": [AIMessage(content="diagnosis")]}},
                {"report": {"report": REPORT, "messages": [AIMessage(content="## Triage: Order Sync")]}},
            ])

    events = []

    async def emit(payload):
        events.append(payload)

    result = await runner._drive(_Graph(), {}, {}, emit, AIMessage, ToolMessage)
    assert result["status"] == "done"
    assert result["report"] == REPORT
    assert result["final_md"] == "## Triage: Order Sync"


# ── Storage round-trip ──────────────────────────────────────────────────────


async def test_storage_report_round_trip(test_db):
    from backend.modules.langgraph_agent import storage

    run = await storage.create_run("error-triage", "exec:42", "Triage n8n execution 42.", "claude-haiku-4-5")
    assert run["report"] is None
    updated = await storage.update_run(run["id"], status="done", report=REPORT, triage_md="## Triage")
    assert updated["report"]["diagnoses"][0]["node_name"] == "HTTP Request"
    listed = await storage.list_runs(agent_id="error-triage")
    assert listed[0]["id"] == run["id"]


# ── Route: the Errors view path ─────────────────────────────────────────────


async def test_triage_route_refuses_purged_execution(install_admin_client, monkeypatch):
    client = install_admin_client
    n8n = importlib.import_module("backend.modules.n8n_proxy.client")

    async def gone(execution_id):
        return None

    monkeypatch.setattr(n8n, "get_execution", gone)
    resp = await client.post("/api/langgraph/triage", json={"agent_id": "error-triage", "execution_id": "99"})
    assert resp.status_code == 404
    detail = resp.json()["detail"]
    assert detail["code"] == "execution_purged"
    assert detail["execution_id"] == "99"


async def test_triage_route_starts_error_triage_on_live_execution(install_admin_client, monkeypatch):
    client = install_admin_client
    n8n = importlib.import_module("backend.modules.n8n_proxy.client")
    runner = importlib.import_module("backend.modules.langgraph_agent.runner")
    started = []

    async def live(execution_id):
        return {"id": execution_id, "status": "error"}

    async def fake_run(run_id, agent_id, error_id, prompt):
        started.append((run_id, agent_id, error_id, prompt))

    monkeypatch.setattr(n8n, "get_execution", live)
    monkeypatch.setattr(runner, "run", fake_run)
    monkeypatch.setattr(runner, "_live_run_id", None)  # fake_run never releases the claim

    resp = await client.post("/api/langgraph/triage", json={"execution_id": "42"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["run"]["agent_id"] == "error-triage"
    assert body["run"]["target"] == "exec:42"
    assert body["run"]["prompt"] == "Triage n8n execution 42."

    detail = await client.get(f"/api/langgraph/runs/{body['run_id']}")
    assert detail.status_code == 200
    assert detail.json()["report"] is None
    assert started and started[0][1] == "error-triage" and started[0][2] is None
    assert started[0][3] == "Triage n8n execution 42."


async def test_agents_route_lists_the_fleet(client):
    resp = await client.get("/api/langgraph/agents")
    assert resp.status_code == 200
    body = resp.json()
    assert body["default"] == "error-triage"
    assert [a["id"] for a in body["agents"]][0] == "error-triage"
