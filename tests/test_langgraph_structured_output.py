"""Structured output in the fleet graphs: the method comes from the model's rules.

No provider call. The payload tests build the real LangChain chat model with a
placeholder key and read the request it would send. They run only when the
optional `langgraph` extra is installed.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from backend.modules.langgraph_agent import runner
from backend.modules.langgraph_agent.agent.structured import RULES_KEY, model_rules, structured

AGENT_DIR = pathlib.Path(runner.__file__).resolve().parent / "agent"


class _Recorder:
    """Stands in for a chat model: records how with_structured_output is called."""

    def __init__(self, metadata=None):
        self.metadata = metadata
        self.calls = []

    def with_structured_output(self, schema, **kwargs):
        self.calls.append((schema, kwargs))
        return "bound"


def test_structured_uses_the_method_in_the_rules():
    llm = _Recorder({RULES_KEY: {"structured_output": "json_schema"}})
    assert structured(llm, dict) == "bound"
    assert llm.calls == [(dict, {"method": "json_schema"})]


@pytest.mark.parametrize("metadata", [None, {}, {RULES_KEY: {}}, {RULES_KEY: {"structured_output": ""}},
                                      {RULES_KEY: "not a dict"}])
def test_structured_without_a_method_is_the_library_default(metadata):
    llm = _Recorder(metadata)
    structured(llm, dict)
    assert llm.calls == [(dict, {})]
    assert model_rules(object()) == {}


def test_runner_attaches_the_structured_method_for_claude_5():
    for model in ("claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2", "claude-haiku-5-5"):
        kwargs = runner.chat_model_kwargs("anthropic", model, 4096, "k")
        assert kwargs["metadata"][RULES_KEY]["structured_output"] == "json_schema", model
    older = runner.chat_model_kwargs("anthropic", "claude-sonnet-4-6", 4096, "k")
    assert older["metadata"][RULES_KEY]["structured_output"] == ""


def test_agent_package_calls_with_structured_output_in_one_place():
    hits = []
    for path in sorted(AGENT_DIR.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr == "with_structured_output":
                hits.append(path.relative_to(AGENT_DIR).as_posix())
    assert set(hits) == {"structured.py"}, hits


def test_agent_package_has_no_backend_import():
    for path in sorted(AGENT_DIR.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            assert not [n for n in names if n == "backend" or n.startswith("backend.")], path.name


# ── Request payloads from the real LangChain models ──────────────────────────


def _schemas():
    from backend.modules.langgraph_agent.agent.audit.graph import AuditReport
    from backend.modules.langgraph_agent.agent.graph_pipeline import Assessment
    from backend.modules.langgraph_agent.agent.graph_pipeline_auto import ReviewVerdict
    from backend.modules.langgraph_agent.agent.graph_remediate import FixTarget
    from backend.modules.langgraph_agent.agent.report import TriageReport

    return [TriageReport, AuditReport, Assessment, FixTarget, ReviewVerdict]


def _payload(llm, schema):
    """The request body the chat model would send for one structured call."""
    from langchain_core.messages import HumanMessage, SystemMessage

    bound = structured(llm, schema).first
    return llm._get_request_payload([SystemMessage(content="s"), HumanMessage(content="h")], **bound.kwargs)


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5", "claude-fable-5-2"])
def test_claude_5_structured_call_sends_a_json_schema_and_forces_no_tool(model):
    pytest.importorskip("langgraph")
    pytest.importorskip("langchain_anthropic")
    llm = runner.make_chat_model("anthropic", model, 4096, "sk-test")
    for schema in _schemas():
        payload = _payload(llm, schema)
        fmt = payload["output_config"]["format"]
        assert fmt["type"] == "json_schema" and fmt["schema"]["type"] == "object", schema.__name__
        assert payload["output_config"]["effort"] == "medium"
        assert payload["max_tokens"] == 16000
        # Nothing these models reject.
        assert not {"tools", "tool_choice", "temperature", "top_p", "top_k"} & payload.keys(), schema.__name__
        assert payload.get("thinking", {"type": "adaptive"}) == {"type": "adaptive"}


def test_older_claude_structured_call_is_unchanged():
    pytest.importorskip("langgraph")
    pytest.importorskip("langchain_anthropic")
    from backend.modules.langgraph_agent.agent.report import TriageReport

    llm = runner.make_chat_model("anthropic", "claude-sonnet-4-6", 4096, "sk-test")
    payload = _payload(llm, TriageReport)
    assert payload["tool_choice"]["type"] == "tool" and payload["tool_choice"]["name"] == "TriageReport"
    assert payload["temperature"] == 0 and "format" not in payload.get("output_config", {})


def test_reviewer_structured_call_on_the_responses_api():
    pytest.importorskip("langgraph")
    pytest.importorskip("langchain_openai")
    from backend.modules.langgraph_agent.agent.graph_pipeline_auto import ReviewVerdict

    llm = runner.make_chat_model("openai", "gpt-6-luna", 4096, "sk-test")
    payload = _payload(llm, ReviewVerdict)
    assert payload["max_output_tokens"] == 25000 and "temperature" not in payload
    assert "messages" not in payload and "max_tokens" not in payload


def test_rules_never_reach_the_provider():
    pytest.importorskip("langgraph")
    pytest.importorskip("langchain_anthropic")
    from backend.modules.langgraph_agent.agent.report import TriageReport

    llm = runner.make_chat_model("anthropic", "claude-sonnet-5-5", 4096, "sk-test")
    payload = _payload(llm, TriageReport)
    assert "metadata" not in payload and RULES_KEY not in str(payload)


# ── A graph end to end, with a recording model ───────────────────────────────


async def test_triage_graph_asks_for_the_report_by_the_models_method():
    pytest.importorskip("langgraph")
    from langchain_core.messages import AIMessage, HumanMessage

    from backend.modules.langgraph_agent.agent.graph import build_graph
    from backend.modules.langgraph_agent.agent.report import TriageReport

    report = TriageReport.model_validate({
        "severity": 3, "category": "config", "summary": "s", "diagnoses": [], "needs_human": False,
        "suggested_actions": [], "recurring": "",
    })

    class _Structured:
        async def ainvoke(self, messages):
            return report

    class _LLM:
        metadata = {RULES_KEY: {"structured_output": "json_schema"}}

        def __init__(self):
            self.methods = []

        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            return AIMessage(content="## Triage: prose")

        def with_structured_output(self, schema, **kwargs):
            self.methods.append(kwargs.get("method"))
            return _Structured()

    llm = _LLM()
    final = await build_graph(llm, []).ainvoke(
        {"messages": [HumanMessage(content="Triage the latest error.")], "triage_target": "latest"})
    assert llm.methods == ["json_schema"]
    assert final["report"]["severity"] == 3
