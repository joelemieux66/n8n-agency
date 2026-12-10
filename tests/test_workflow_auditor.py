"""Workflow Auditor: the deterministic checks and the resolve/check/assess graph."""

from __future__ import annotations

import pytest

from backend.modules.langgraph_agent.agent.audit import checks


def _wf(**over):
    base = {
        "id": "wf1",
        "name": "Order Sync",
        "active": True,
        "settings": {"errorWorkflow": "err1", "executionOrder": "v1"},
        "nodes": [
            {"name": "Schedule", "type": "n8n-nodes-base.scheduleTrigger", "parameters": {}},
            {
                "name": "Fetch Orders", "type": "n8n-nodes-base.httpRequest", "retryOnFail": True,
                "parameters": {"url": "https://api.example.com/orders", "options": {"timeout": 30000}},
            },
            {
                "name": "Post to Slack", "type": "n8n-nodes-base.slack",
                "credentials": {"slackApi": {"id": "c1", "name": "Slack"}},
                "parameters": {"text": "={{ $('Fetch Orders').item.json.total }}"},
            },
        ],
        "connections": {
            "Schedule": {"main": [[{"node": "Fetch Orders", "type": "main", "index": 0}]]},
            "Fetch Orders": {"main": [[{"node": "Post to Slack", "type": "main", "index": 0}]]},
        },
    }
    base.update(over)
    return base


def _checks(findings):
    return sorted({f.check for f in findings})


# ── Checks ──────────────────────────────────────────────────────────────────


def test_clean_workflow_has_no_findings():
    assert checks.run_checks(_wf()) == []
    assert checks.score([]) == 100


def test_missing_error_workflow_and_legacy_order():
    wf = _wf(settings={"executionOrder": "v0"})
    found = checks.run_checks(wf)
    assert _checks(found) == ["error_workflow_missing", "legacy_execution_order"]


def test_no_trigger_is_high_and_manual_only_is_info():
    wf = _wf()
    wf["nodes"][0] = {"name": "Start", "type": "n8n-nodes-base.set", "parameters": {}}
    assert "no_trigger" in _checks(checks.run_checks(wf))
    wf["nodes"][0] = {"name": "Manual", "type": "n8n-nodes-base.manualTrigger", "parameters": {}}
    wf["connections"] = {"Manual": {"main": [[{"node": "Fetch Orders", "type": "main", "index": 0}]]},
                         "Fetch Orders": {"main": [[{"node": "Post to Slack", "type": "main", "index": 0}]]}}
    assert "manual_only" in _checks(checks.run_checks(wf))


def test_orphan_disabled_and_dangling():
    wf = _wf()
    wf["nodes"].append({"name": "Lonely", "type": "n8n-nodes-base.set", "disabled": True, "parameters": {}})
    wf["connections"]["Ghost"] = {"main": [[{"node": "Nowhere", "type": "main", "index": 0}]]}
    found = checks.run_checks(wf)
    by = {f.check: f for f in found}
    assert by["orphan_node"].node == "Lonely"
    assert by["disabled_node"].node == "Lonely"
    assert sum(1 for f in found if f.check == "dangling_connection") == 2


def test_unknown_node_reference_in_expression():
    wf = _wf()
    wf["nodes"][2]["parameters"]["text"] = '={{ $("Fetch Order").item.json.total }} and {{ $node["Old"].json.x }}'
    refs = [f for f in checks.run_checks(wf) if f.check == "unknown_node_reference"]
    assert {"Fetch Order" in f.message for f in refs} == {True, False}
    assert all(f.severity == "high" and f.node == "Post to Slack" for f in refs)
    assert len(refs) == 2


def test_hardcoded_secret_never_quotes_the_value():
    wf = _wf()
    wf["nodes"][1]["parameters"]["headerParameters"] = {
        "parameters": [{"name": "Authorization", "value": "Bearer abcdefghijklmnopqrstuvwxyz0123"}]
    }
    wf["nodes"][1]["parameters"]["apiKey"] = "supersecretvalue99"
    wf["nodes"][1]["parameters"]["safe_expr_token"] = "={{ $env.API_TOKEN }}"
    found = [f for f in checks.run_checks(wf) if f.check == "hardcoded_secret"]
    assert len(found) == 2
    for f in found:
        assert "abcdefghijklmnopqrstuvwxyz0123" not in f.message
        assert "supersecretvalue99" not in f.message
        assert f.severity == "high"


def test_http_and_code_and_credentials():
    wf = _wf()
    wf["nodes"][1].pop("retryOnFail")
    wf["nodes"][1]["parameters"]["options"] = {}
    wf["nodes"][2].pop("credentials")
    wf["nodes"].append({"name": "Transform", "type": "n8n-nodes-base.code", "parameters": {"jsCode": "   "}})
    wf["connections"]["Post to Slack"] = {"main": [[{"node": "Transform", "type": "main", "index": 0}]]}
    assert _checks(checks.run_checks(wf)) == ["empty_code", "http_no_retry", "http_no_timeout", "missing_credentials"]


def test_pinned_data_and_size_and_score():
    wf = _wf(pinData={"Fetch Orders": [{"json": {}}]})
    for i in range(45):
        wf["nodes"].append({"name": f"Set {i}", "type": "n8n-nodes-base.set", "parameters": {}})
        wf["connections"][f"Set {i - 1}" if i else "Post to Slack"] = {
            "main": [[{"node": f"Set {i}", "type": "main", "index": 0}]]
        }
    found = checks.run_checks(wf)
    assert {"pinned_data", "large_workflow"} <= set(_checks(found))
    assert checks.score(found) == 100  # info findings do not cost points
    assert checks.score([checks.Finding("x", "high", "", "", ""), checks.Finding("y", "medium", "", "", "")]) == 72


def test_digest_carries_no_parameter_values():
    wf = _wf()
    wf["nodes"][1]["parameters"]["apiKey"] = "supersecretvalue99"
    text = str(checks.digest(wf))
    assert "supersecretvalue99" not in text and "api.example.com" not in text
    assert "Fetch Orders" in text and "httpRequest" in text


# ── Graph ───────────────────────────────────────────────────────────────────


class _Structured:
    def __init__(self, result):
        self._result = result

    async def ainvoke(self, messages):
        self.messages = messages
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _LLM:
    def __init__(self, result):
        self.structured = _Structured(result)

    def with_structured_output(self, schema):
        return self.structured


async def _run(llm, ops, target):
    pytest.importorskip("langgraph")
    from langchain_core.messages import HumanMessage

    from backend.modules.langgraph_agent.agent.audit.graph import build_audit_graph

    graph = build_audit_graph(llm, ops)
    return await graph.ainvoke({
        "messages": [HumanMessage(content=f"Audit workflow {target}.")],
        "triage_target": target, "workflow": None, "findings": [], "report": None,
    })


async def test_graph_resolves_checks_and_assesses():
    pytest.importorskip("langgraph")
    from backend.modules.langgraph_agent.agent.audit.graph import AuditFinding, AuditReport

    wf = _wf(settings={})
    wf["nodes"][1]["parameters"]["apiKey"] = "supersecretvalue99"
    seen = []

    async def resolve(target):
        seen.append(target)
        return wf

    report = AuditReport(score=70, summary="A literal key sits in the HTTP node and nothing alerts on failure.",
                         findings=[AuditFinding(severity="high", node="Fetch Orders", title="Literal secret",
                                                detail="apiKey is hard-coded.", fix="Move it to a credential.")],
                         suggestions=["Add an error workflow that posts to Slack."])
    llm = _LLM(report)
    final = await _run(llm, {"resolve": resolve}, "wf1")

    assert seen == ["wf1"]
    assert final["report"]["score"] == 70
    assert final["report"]["findings"][0]["node"] == "Fetch Orders"
    names = [getattr(m, "name", None) for m in final["messages"]]
    assert names[1:4] == ["resolve", "check", "assess"]
    assert final["messages"][-1].content.startswith("## Workflow audit: Order Sync")
    assert "Move it to a credential." in final["messages"][-1].content
    # The model prompt carries the digest and findings, never the literal secret.
    prompt_text = "".join(str(m.content) for m in llm.structured.messages)
    assert "supersecretvalue99" not in prompt_text and "hardcoded_secret" in prompt_text


async def test_graph_falls_back_to_static_report():
    wf = _wf(settings={})

    async def resolve(target):
        return wf

    final = await _run(_LLM(RuntimeError("model down")), {"resolve": resolve}, "Order Sync")
    assert final["report"]["score"] == 92
    assert final["report"]["findings"][0]["title"] == "error workflow missing"
    assert "no model assessment" in final["report"]["summary"]


async def test_graph_stops_when_nothing_matches():
    async def resolve(target):
        return None

    final = await _run(_LLM(None), {"resolve": resolve}, "nope")
    assert final["report"] is None
    assert final["workflow"] is None
    assert "No workflow matched 'nope'" in final["messages"][-1].content


# ── Catalog ─────────────────────────────────────────────────────────────────


def test_auditor_is_registered_after_health_reporter():
    from backend.modules.langgraph_agent import registry

    ids = [a.id for a in registry.all_agents()]
    assert ids.index("workflow-auditor") == ids.index("health-reporter") + 1
    a = registry.get_agent("workflow-auditor")
    assert a.kickoff(None, "") == "Audit the workflow behind the most recent error."
    assert a.kickoff(7, "") == "Audit the workflow behind n8n Agency error id 7."
    assert a.kickoff(None, "Order Sync") == "Audit workflow Order Sync."
