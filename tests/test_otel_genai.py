"""Service GenAI spans: a non-n8n service exports gen_ai.* spans that name the calling workflow."""

import json
import time

import pytest

from backend.config import settings
from backend.database import get_db
from backend.modules.llm_cost.lifecycle import runtime
from backend.modules.observability import genai, ingest

pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")

TRACE = "7a" * 16


def _kv(key, value):
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": value}}


def _payload(spans, resource=None):
    res = {"service.name": "stock-intel", **(resource or {})}
    return {"resourceSpans": [{
        "resource": {"attributes": [_kv(k, v) for k, v in res.items()]},
        "scopeSpans": [{"scope": {"name": "stockintel.telemetry"}, "spans": spans}],
    }]}


def _span(span_id, attrs, start=None):
    start = start or time.time_ns()
    return {"traceId": TRACE, "spanId": span_id, "name": "chat " + attrs.get("gen_ai.request.model", ""),
            "kind": 3, "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + 2_000_000_000),
            "status": {"code": 1}, "attributes": [_kv(k, v) for k, v in attrs.items()]}


@pytest.fixture
def otel_open(monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    monkeypatch.setattr(ingest, "_name_to_id", lambda org_id="": {"lab1": "inst-lab1"})


async def _post(client, payload):
    r = await client.post("/api/otel/v1/traces", content=json.dumps(payload),
                          headers={"Content-Type": "application/json"})
    assert r.status_code == 200
    db = await get_db()
    return {r["span_id"]: dict(r) for r in await db.fetch("SELECT * FROM otel_spans WHERE trace_id = ?", (TRACE,))}


def test_cost_row_ignores_non_genai_spans():
    assert genai.cost_row("s1", {"http.method": "GET"}, "now") is None


def test_reported_cost_wins_over_estimate():
    row = genai.cost_row("s1", {"gen_ai.request.model": "claude-sonnet-4-5", "gen_ai.usage.input_tokens": 1000,
                                "gen_ai.usage.output_tokens": 200, "gen_ai.usage.cost": 0.0123}, "now")
    assert row["cost_usd"] == 0.0123 and row["cost_is_estimate"] == 0 and row["cost_source"] == genai.SOURCE


def test_local_provider_is_free():
    row = genai.cost_row("s1", {"gen_ai.request.model": "qwen3:14b", "gen_ai.provider.name": "ollama",
                                "gen_ai.usage.input_tokens": 500}, "now")
    assert row["cost_usd"] == 0.0 and row["cost_is_estimate"] == 0


async def test_service_span_is_priced_and_attributed(client, otel_open):
    spans = await _post(client, _payload([
        _span("0000000000000001", {"gen_ai.operation.name": "chat", "gen_ai.provider.name": "anthropic",
                                   "gen_ai.request.model": "claude-sonnet-4-5", "gen_ai.usage.input_tokens": 1200,
                                   "gen_ai.usage.output_tokens": 300, "n8n.workflow.id": "wfDaily",
                                   "n8n.workflow.name": "Stock Intel Daily", "n8n.execution.id": "901"}),
        _span("0000000000000002", {"gen_ai.provider.name": "openrouter", "gen_ai.request.model": "openai/gpt-4o",
                                   "gen_ai.usage.input_tokens": 800, "gen_ai.usage.output_tokens": 100,
                                   "gen_ai.usage.cost": 0.004, "n8n.workflow.id": "wfEntry"}),
        _span("0000000000000003", {"gen_ai.provider.name": "ollama", "gen_ai.request.model": "qwen3:14b",
                                   "gen_ai.usage.input_tokens": 400, "n8n.workflow.id": "wfDaily"}),
    ], {"agd.instance.name": "lab1"}))

    a = spans["0000000000000001"]
    assert a["instance_id"] == "inst-lab1" and a["workflow_id"] == "wfDaily"
    assert a["model"] == "claude-sonnet-4-5" and a["tokens_in"] == 1200 and a["tokens_out"] == 300
    assert a["cost_source"] == genai.SOURCE and a["cost_usd"] > 0
    assert spans["0000000000000002"]["cost_usd"] == pytest.approx(0.004)

    refs = {(r["workflow_id"], r["platform"], r["model_key"]): r for r in await runtime.collect(30)}
    daily = refs[("wfDaily", "anthropic", "claude-sonnet-4-5")]
    assert daily["instance_id"] == "inst-lab1" and daily["workflow_name"] == "Stock Intel Daily"
    assert daily["calls"] == 1 and daily["tokens_in"] == 1200
    assert ("wfEntry", "openrouter", "gpt-4o") in refs
    assert not any(k[2].startswith("qwen3") for k in refs)


async def test_service_span_does_not_replace_backfilled_trace(client, otel_open, monkeypatch):
    from backend.modules.observability import storage

    called = []

    async def spy(inst, exec_id):
        called.append(exec_id)
        return 0

    monkeypatch.setattr(storage, "delete_backfill_spans", spy)
    await _post(client, _payload([_span("0000000000000009", {
        "gen_ai.request.model": "gpt-4o", "n8n.workflow.id": "wfDaily", "n8n.execution.id": "902"})],
        {"agd.instance.name": "lab1"}))
    assert called == []


async def test_unclaimed_service_span_groups_under_the_service(client, otel_open):
    await _post(client, _payload([_span("000000000000000a", {
        "gen_ai.provider.name": "anthropic", "gen_ai.request.model": "claude-opus-4-1"})],
        {"agd.instance.name": "lab1"}))
    refs = {(r["workflow_id"], r["model_key"]): r for r in await runtime.collect(30)}
    ref = refs[("service:stock-intel", "claude-opus-4-1")]
    assert ref["workflow_name"] == "stock-intel" and ref["instance_id"] == "inst-lab1"


def test_n8n_agent_span_is_not_priced_but_its_model_calls_are():
    """The agent span carries the total of its chat spans; pricing both would count every token twice."""
    from backend.modules.observability import genai

    usage = {"gen_ai.request.model": "openai/gpt-4o-mini", "gen_ai.usage.input_tokens": 900,
             "gen_ai.usage.output_tokens": 30}
    agent = {**usage, "gen_ai.operation.name": "invoke_agent", "n8n.node.type": "@n8n/n8n-nodes-langchain.agent"}
    chat = {**usage, "gen_ai.operation.name": "chat", "n8n.node.type": "@n8n/n8n-nodes-langchain.lmChatOpenAi"}
    service = {**usage, "gen_ai.operation.name": "invoke_agent"}
    assert genai.cost_row("a", agent, "now") is None
    assert genai.cost_row("c", chat, "now")["tokens_in"] == 900
    assert genai.cost_row("s", service, "now")["tokens_in"] == 900


def _run(json_out):
    return {"data": {"ai_languageModel": [[{"json": json_out}]]}}


def test_rundata_reader_prefers_reported_usage_and_falls_back_to_the_estimate():
    """Shapes recorded on an n8n Cloud instance on 2026-11-22 (lmChatOpenAi 1.3)."""
    from backend.modules.observability import cost

    gen = {"response": {"generations": [[{"text": "", "generationInfo": {"model_name": "gpt-4o-mini"}}]]}}
    estimate = _run({**gen, "tokenUsageEstimate": {"promptTokens": 2428, "completionTokens": 0, "totalTokens": 2428}})
    reported = _run({**gen, "tokenUsage": {"promptTokens": 10, "completionTokens": 2},
                     "tokenUsageEstimate": {"promptTokens": 99, "completionTokens": 99}})
    assert cost._token_usage(estimate) == (
        {"promptTokens": 2428, "completionTokens": 0, "totalTokens": 2428}, cost.SOURCE_ESTIMATED)
    assert cost._token_usage(reported)[1] == cost.SOURCE_REPORTED
    assert cost._token_usage(reported)[0]["promptTokens"] == 10
    assert cost._token_usage(_run({"messages": [], "estimatedTokens": 12})) == (None, "")
    assert cost._model_for(estimate) == "gpt-4o-mini"
    assert cost._model_for(_run({"options": {"model": "openai/gpt-4o"}})) == "openai/gpt-4o"


def test_pull_selects_instances_by_name_or_id(monkeypatch):
    from backend.modules.observability import pull

    insts = [{"id": "aaa111", "name": "fde-dev"}, {"id": "bbb222", "name": "fde-prod"}, {"id": "ccc333", "name": "Lab"}]
    monkeypatch.setattr(pull, "get_instances", lambda: insts)
    monkeypatch.setattr(pull.settings, "agd_llm_pull_instances", "")
    assert pull.selected() == []
    assert pull.status()["enabled"] is False
    monkeypatch.setattr(pull.settings, "agd_llm_pull_instances", " FDE-DEV , ccc333 ")
    assert [i["name"] for i in pull.selected()] == ["fde-dev", "Lab"]
    assert pull.interval_sec() >= pull.MIN_INTERVAL_SEC


def test_model_node_detection_counts_language_model_nodes_only():
    from backend.modules.observability import backfill

    def wf(*types):
        return {"nodes": [{"type": t} for t in types]}

    assert backfill.has_model_node(wf("n8n-nodes-base.set", "@n8n/n8n-nodes-langchain.lmChatOpenAi"))
    assert backfill.has_model_node(wf("@n8n/n8n-nodes-langchain.lmOllama"))
    assert not backfill.has_model_node(wf("@n8n/n8n-nodes-langchain.agent", "@n8n/n8n-nodes-langchain.toolWorkflow"))
    assert not backfill.has_model_node(wf("n8n-nodes-base.httpRequest", "@n8n/n8n-nodes-langchain.mcpTrigger"))
    assert not backfill.has_model_node({})
