"""OTLP trace receiver: gating, decode, storage, and the trace query API.

Builds real OTLP protobuf (and JSON) payloads with opentelemetry-proto and
drives them through the HTTP receiver, mirroring how n8n's native exporter posts
to /api/otel/v1/traces.
"""

import pytest

from backend.config import settings

# opentelemetry-proto is a hard dep of the observability module.
otlp = pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
from google.protobuf.json_format import MessageToJson  # noqa: E402
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest  # noqa: E402
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue  # noqa: E402


def _kv(key: str, value: str) -> KeyValue:
    return KeyValue(key=key, value=AnyValue(string_value=value))


def _sample_request() -> ExportTraceServiceRequest:
    """One execution: a workflow.execute root span + one failing node.execute child."""
    req = ExportTraceServiceRequest()
    rs = req.resource_spans.add()
    rs.resource.attributes.append(_kv("service.name", "n8n"))
    ss = rs.scope_spans.add()

    wf = ss.spans.add()
    wf.trace_id = b"\x11" * 16
    wf.span_id = b"\x01" * 8
    wf.name = "workflow.execute"
    wf.kind = 1
    wf.start_time_unix_nano = 1_000_000_000
    wf.end_time_unix_nano = 1_500_000_000
    wf.status.code = 1  # OK
    wf.attributes.append(_kv("n8n.workflow.id", "wf123"))
    wf.attributes.append(_kv("n8n.workflow.name", "Engagement Tracker"))
    wf.attributes.append(_kv("n8n.execution.id", "7989"))

    node = ss.spans.add()
    node.trace_id = b"\x11" * 16
    node.span_id = b"\x02" * 8
    node.parent_span_id = b"\x01" * 8
    node.name = "node.execute"
    node.kind = 1
    node.start_time_unix_nano = 1_100_000_000
    node.end_time_unix_nano = 1_400_000_000
    node.status.code = 2  # ERROR
    node.attributes.append(_kv("n8n.node.name", "HTTP Request"))
    return req


PB = {"Content-Type": "application/x-protobuf"}


@pytest.fixture
def otel_open(monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    monkeypatch.setattr(settings, "agd_open_ingest", True)


async def _post(client, req=None, headers=None):
    return await client.post(
        "/api/otel/v1/traces",
        content=(req or _sample_request()).SerializeToString(),
        headers=headers or PB,
    )


TRACE_HEX = ("11" * 16)


# ── Gating ────────────────────────────────────────────────────────────────────


async def test_ingest_404_when_disabled(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", False)
    r = await client.post(
        "/api/otel/v1/traces",
        content=_sample_request().SerializeToString(),
        headers={"Content-Type": "application/x-protobuf"},
    )
    assert r.status_code == 404


async def test_ingest_refused_without_a_configured_token(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    monkeypatch.setattr(settings, "agd_open_ingest", False)
    assert (await _post(client)).status_code == 401
    assert (await _post(client, headers={**PB, "Authorization": "Bearer anything"})).status_code == 401
    assert (await client.get("/api/otel/traces")).json()["traces"] == []
    # The opt-out restores the open receiver.
    monkeypatch.setattr(settings, "agd_open_ingest", True)
    assert (await _post(client)).status_code == 200


async def test_ingest_rejects_bad_token(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "otel-secret")
    r = await client.post(
        "/api/otel/v1/traces",
        content=_sample_request().SerializeToString(),
        headers={"Content-Type": "application/x-protobuf", "Authorization": "Bearer wrong"},
    )
    assert r.status_code == 401


async def test_ingest_accepts_bearer_token(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "otel-secret")
    r = await client.post(
        "/api/otel/v1/traces",
        content=_sample_request().SerializeToString(),
        headers={"Content-Type": "application/x-protobuf", "Authorization": "Bearer otel-secret"},
    )
    assert r.status_code == 200


# ── Decode + storage + query ──────────────────────────────────────────────────


async def test_protobuf_ingest_stores_and_queries(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")  # open path

    r = await client.post(
        "/api/otel/v1/traces",
        content=_sample_request().SerializeToString(),
        headers={"Content-Type": "application/x-protobuf"},
    )
    assert r.status_code == 200

    traces = (await client.get("/api/otel/traces")).json()["traces"]
    ours = [t for t in traces if t["trace_id"] == TRACE_HEX]
    assert len(ours) == 1
    t = ours[0]
    assert t["span_count"] == 2
    assert t["has_error"] is True
    assert t["workflow_name"] == "Engagement Tracker"
    assert t["execution_id"] == "7989"

    detail = (await client.get(f"/api/otel/traces/{TRACE_HEX}")).json()["spans"]
    assert len(detail) == 2
    root = next(s for s in detail if s["parent_id"] == "")
    child = next(s for s in detail if s["parent_id"] != "")
    assert root["name"] == "workflow.execute"
    assert child["status"] == "ERROR"
    assert child["parent_id"] == root["span_id"]
    # Resource attributes are preserved on every span for later attribution work.
    assert root["attributes"].get("resource.service.name") == "n8n"


async def test_ingest_dedupes_on_replay(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    body = _sample_request().SerializeToString()
    headers = {"Content-Type": "application/x-protobuf"}
    assert (await client.post("/api/otel/v1/traces", content=body, headers=headers)).status_code == 200
    assert (await client.post("/api/otel/v1/traces", content=body, headers=headers)).status_code == 200
    # Same (trace_id, span_id) pairs must not double-insert.
    detail = (await client.get(f"/api/otel/traces/{TRACE_HEX}")).json()["spans"]
    assert len(detail) == 2


async def test_by_execution_lookup(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    await client.post(
        "/api/otel/v1/traces",
        content=_sample_request().SerializeToString(),
        headers={"Content-Type": "application/x-protobuf"},
    )
    r = (await client.get("/api/otel/by-execution/7989")).json()
    assert r["trace_id"] == TRACE_HEX
    assert len(r["spans"]) == 2
    # Unknown execution resolves to an empty result, not an error.
    empty = (await client.get("/api/otel/by-execution/nope-404")).json()
    assert empty["trace_id"] == "" and empty["spans"] == []


async def test_metrics_summary(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    await client.post(
        "/api/otel/v1/traces",
        content=_sample_request().SerializeToString(),
        headers={"Content-Type": "application/x-protobuf"},
    )
    m = (await client.get("/api/otel/metrics?window_hours=24")).json()
    assert m["executions"] >= 1
    assert m["errors"] >= 1  # the root carries no execution status, so the ERROR node span decides
    assert m["error_rate"] > 0
    # Root trace spans 1.0s -> 1.5s == 500ms; min-start/max-end per trace.
    assert m["p50_ms"] == 500.0


def _status_request(trace: bytes, exec_status: str, node_code: int) -> ExportTraceServiceRequest:
    """The sample execution under another trace id, with a root execution status and a node status code."""
    req = _sample_request()
    spans = req.resource_spans[0].scope_spans[0].spans
    for sp in spans:
        sp.trace_id = trace
    spans[0].attributes.append(_kv("n8n.execution.status", exec_status))
    spans[1].status.code = node_code
    return req


async def test_metrics_errors_follow_the_root_execution_status(client, otel_open):
    # A node that continued past an error is an ERROR span on a run n8n calls success.
    await _post(client, _status_request(b"\x21" * 16, "success", 2))
    m = (await client.get("/api/otel/metrics?window_hours=24")).json()
    assert (m["executions"], m["errors"], m["error_rate"]) == (1, 0, 0.0)
    await _post(client, _status_request(b"\x22" * 16, "error", 1))
    await _post(client, _status_request(b"\x23" * 16, "crashed", 1))
    m = (await client.get("/api/otel/metrics?window_hours=24")).json()
    assert (m["executions"], m["errors"]) == (3, 2)


def test_trace_failed_reads_the_status_before_the_spans():
    from backend.modules.observability import storage

    assert storage._trace_failed("success", 1) is False
    assert storage._trace_failed("Error", 0) is True
    assert storage._trace_failed("crashed", 0) is True
    assert storage._trace_failed("canceled", 1) is False
    assert storage._trace_failed(None, 1) is True
    assert storage._trace_failed("", 0) is False


async def test_traces_workflow_filter(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    await client.post(
        "/api/otel/v1/traces",
        content=_sample_request().SerializeToString(),
        headers={"Content-Type": "application/x-protobuf"},
    )
    hit = (await client.get("/api/otel/traces?workflow_id=wf123")).json()["traces"]
    assert any(t["trace_id"] == TRACE_HEX for t in hit)
    miss = (await client.get("/api/otel/traces?workflow_id=does-not-exist")).json()["traces"]
    assert all(t["trace_id"] != TRACE_HEX for t in miss)


async def test_pricing_bundled_and_normalize():
    from backend import pricing
    p = pricing.price_for("claude-sonnet-4-6")
    assert p and p["in"] == 3.0 and p["out"] == 15.0 and p["source"] == "bundled" and p["estimate"]
    # Vendor prefix + dotted variant should normalize to the same entry.
    p2 = pricing.price_for("anthropic/claude-sonnet-4.6")
    assert p2 and p2["in"] == 3.0
    assert pricing.price_for("totally-unknown-model-xyz") is None


async def test_pricing_local_tier():
    from backend import pricing
    # A local model unknown to every table prices as an exact $0, not "unknown".
    p = pricing.price_for("llama3.1:8b", is_local=True)
    assert p and p["in"] == 0.0 and p["out"] == 0.0
    assert p["source"] == "local" and p["estimate"] is False
    # Same model without the local flag stays unpriced (falls through to None).
    assert pricing.price_for("llama3.1:8b") is None
    # is_local with no model string still resolves to the $0 local tier.
    assert pricing.price_for("", is_local=True)["source"] == "local"


async def test_fix_mojibake_repairs_double_encoded_names():
    from backend.modules.observability.ingest import _fix_mojibake

    # An em-dash that arrived double-encoded (UTF-8 bytes read as cp1252).
    assert _fix_mojibake("Job Hunt â€” Build Packages") == "Job Hunt — Build Packages"
    # A correctly-encoded em-dash carries no marker and is left untouched.
    assert _fix_mojibake("A — B") == "A — B"
    # Plain ASCII and empty strings are untouched.
    assert _fix_mojibake("Email Assistant 4 - get many") == "Email Assistant 4 - get many"
    assert _fix_mojibake("") == ""


def _ai_request():
    """A trace with an AI language-model node (workflow root + one node span)."""
    req = ExportTraceServiceRequest()
    rs = req.resource_spans.add()
    rs.resource.attributes.append(_kv("service.name", "n8n"))
    ss = rs.scope_spans.add()
    wf = ss.spans.add()
    wf.trace_id = b"\x33" * 16
    wf.span_id = b"\x01" * 8
    wf.name = "workflow.execute"
    wf.start_time_unix_nano = 1_000_000_000
    wf.end_time_unix_nano = 2_000_000_000
    wf.status.code = 1
    wf.attributes.append(_kv("n8n.workflow.name", "Cost WF"))
    wf.attributes.append(_kv("n8n.execution.id", "9001"))
    node = ss.spans.add()
    node.trace_id = b"\x33" * 16
    node.span_id = b"\x02" * 8
    node.parent_span_id = b"\x01" * 8
    node.name = "node.execute"
    node.start_time_unix_nano = 1_100_000_000
    node.end_time_unix_nano = 1_900_000_000
    node.status.code = 1
    node.attributes.append(_kv("n8n.node.name", "Sonnet 4.6"))
    node.attributes.append(_kv("n8n.node.type", "@n8n/n8n-nodes-langchain.lmChatAnthropic"))
    return req


COST_TRACE_HEX = "33" * 16


async def test_cost_enrichment_from_rundata(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")

    from backend.modules.observability import cost

    async def fake_raw(execution_id):
        assert execution_id == "9001"
        return {"data": {"resultData": {"runData": {
            "Sonnet 4.6": [{
                "data": {"ai_languageModel": [[{"json": {
                    "tokenUsage": {"promptTokens": 1000, "completionTokens": 200, "totalTokens": 1200},
                    "options": {"model": "claude-sonnet-4-6"},
                }}]]},
            }],
        }}}}

    monkeypatch.setattr(cost.n8n_client, "get_execution_raw", fake_raw)

    await client.post(
        "/api/otel/v1/traces",
        content=_ai_request().SerializeToString(),
        headers={"Content-Type": "application/x-protobuf"},
    )
    # GET the trace triggers lazy enrichment.
    spans = (await client.get(f"/api/otel/traces/{COST_TRACE_HEX}")).json()["spans"]
    ai = next(s for s in spans if s["name"] == "node.execute")
    assert ai["model"] == "claude-sonnet-4-6"
    assert ai["tokens_in"] == 1000 and ai["tokens_out"] == 200
    # 1000/1e6*3 + 200/1e6*15 = 0.003 + 0.003 = 0.006
    assert abs(ai["cost_usd"] - 0.006) < 1e-9
    assert ai["cost_source"] == "n8n-rundata"
    # Trace list surfaces the rolled-up cost.
    traces = (await client.get("/api/otel/traces")).json()["traces"]
    t = next(t for t in traces if t["trace_id"] == COST_TRACE_HEX)
    assert abs(t["cost_usd"] - 0.006) < 1e-9 and t["has_cost"]


def _ollama_request():
    """A trace with an Ollama AI node (always local, $0 by construction)."""
    req = ExportTraceServiceRequest()
    rs = req.resource_spans.add()
    rs.resource.attributes.append(_kv("service.name", "n8n"))
    ss = rs.scope_spans.add()
    wf = ss.spans.add()
    wf.trace_id = b"\x44" * 16
    wf.span_id = b"\x01" * 8
    wf.name = "workflow.execute"
    wf.start_time_unix_nano = 1_000_000_000
    wf.end_time_unix_nano = 2_000_000_000
    wf.status.code = 1
    wf.attributes.append(_kv("n8n.workflow.name", "Local WF"))
    wf.attributes.append(_kv("n8n.execution.id", "9002"))
    node = ss.spans.add()
    node.trace_id = b"\x44" * 16
    node.span_id = b"\x02" * 8
    node.parent_span_id = b"\x01" * 8
    node.name = "node.execute"
    node.start_time_unix_nano = 1_100_000_000
    node.end_time_unix_nano = 1_900_000_000
    node.status.code = 1
    node.attributes.append(_kv("n8n.node.name", "Ollama Chat"))
    node.attributes.append(_kv("n8n.node.type", "@n8n/n8n-nodes-langchain.lmChatOllama"))
    return req


LOCAL_TRACE_HEX = "44" * 16


async def test_cost_enrichment_local_model_is_free(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")

    from backend.modules.observability import cost

    async def fake_raw(execution_id):
        assert execution_id == "9002"
        return {"data": {"resultData": {"runData": {
            "Ollama Chat": [{
                "data": {"ai_languageModel": [[{"json": {
                    "tokenUsage": {"promptTokens": 500, "completionTokens": 120, "totalTokens": 620},
                    "options": {"model": "llama3.1:8b"},
                }}]]},
            }],
        }}}}

    monkeypatch.setattr(cost.n8n_client, "get_execution_raw", fake_raw)
    await client.post(
        "/api/otel/v1/traces",
        content=_ollama_request().SerializeToString(),
        headers={"Content-Type": "application/x-protobuf"},
    )
    spans = (await client.get(f"/api/otel/traces/{LOCAL_TRACE_HEX}")).json()["spans"]
    ai = next(s for s in spans if s["name"] == "node.execute")
    # Tokens are captured; cost is exactly zero and tagged local, not "unknown".
    assert ai["tokens_in"] == 500 and ai["tokens_out"] == 120
    assert ai["cost_usd"] == 0.0
    assert ai["price_source"] == "local"
    assert ai["cost_is_estimate"] is False


async def test_json_ingest_path(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    payload = MessageToJson(_sample_request())
    r = await client.post(
        "/api/otel/v1/traces",
        content=payload,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200
    detail = (await client.get(f"/api/otel/traces/{TRACE_HEX}")).json()["spans"]
    assert len(detail) == 2


# ── AGD Enterprise: auth, guard, workspace scope ─────────────────────────────


async def test_ingest_accepts_x_agd_otel_token_header(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "otel-secret")
    r = await _post(client, headers={**PB, "x-agd-otel-token": "otel-secret"})
    assert r.status_code == 200
    r = await _post(client)
    assert r.status_code == 401


async def test_ingest_bypasses_require_auth_but_queries_do_not(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "otel-secret")
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", "admin-tok")
    r = await _post(client, headers={**PB, "Authorization": "Bearer otel-secret"})
    assert r.status_code == 200
    assert (await client.get("/api/otel/traces")).status_code == 401
    ok = await client.get("/api/otel/traces?instance_id=all", headers={"Authorization": "Bearer admin-tok"})
    assert ok.status_code == 200
    assert any(t["trace_id"] == TRACE_HEX for t in ok.json()["traces"])


async def test_backfill_run_requires_operator(client, monkeypatch):
    monkeypatch.setattr(settings, "agd_require_auth", True)
    monkeypatch.setattr(settings, "agd_admin_token", "admin-tok")
    r = await client.post("/api/otel/backfill/run", json={})
    assert r.status_code == 401
    r = await client.post("/api/otel/pricing/refresh")
    assert r.status_code == 401


async def test_ingest_body_cap(client, otel_open, monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_max_body_bytes", 16)
    r = await _post(client)
    assert r.status_code == 413


async def test_gzip_ingest_is_decompressed(client, otel_open):
    """An OpenTelemetry Collector's otlp_http exporter gzips by default."""
    import gzip

    r = await client.post("/api/otel/v1/traces", content=gzip.compress(_sample_request().SerializeToString()),
                          headers={**PB, "Content-Encoding": "gzip"})
    assert r.status_code == 200
    traces = (await client.get("/api/otel/traces")).json()["traces"]
    assert [t["span_count"] for t in traces if t["trace_id"] == TRACE_HEX] == [2]


async def test_gzip_cap_applies_to_the_decompressed_size(client, otel_open, monkeypatch):
    import gzip

    bomb = gzip.compress(b"\0" * 1_000_000)
    monkeypatch.setattr(settings, "agd_otel_max_body_bytes", 64_000)
    assert len(bomb) < 64_000
    r = await client.post("/api/otel/v1/traces", content=bomb, headers={**PB, "Content-Encoding": "gzip"})
    assert r.status_code == 413


def test_gunzip_reads_every_member_and_caps_the_total():
    import gzip

    from backend.modules.observability.router import _gunzip_capped, _TooLarge

    two = gzip.compress(b"a" * 100) + gzip.compress(b"b" * 50)
    assert _gunzip_capped(two, 0) == b"a" * 100 + b"b" * 50
    assert _gunzip_capped(two, 150) == b"a" * 100 + b"b" * 50
    with pytest.raises(_TooLarge):
        _gunzip_capped(two, 120)  # each member fits alone; together they do not
    with pytest.raises(EOFError):
        _gunzip_capped(gzip.compress(b"a" * 100) + gzip.compress(b"b" * 50)[:-6], 0)


def test_gunzip_many_small_members_is_linear():
    import gzip
    import time

    from backend.modules.observability.router import _gunzip_capped

    one = gzip.compress(b"x")
    data = one * 100_000  # about 2 MiB of one-byte members
    started = time.perf_counter()
    assert _gunzip_capped(data, 0) == b"x" * 100_000
    assert time.perf_counter() - started < 2.0, "concatenated members must not be quadratic"


async def test_bad_or_unknown_encoding_is_refused(client, otel_open):
    r = await client.post("/api/otel/v1/traces", content=b"not gzip", headers={**PB, "Content-Encoding": "gzip"})
    assert r.status_code == 400
    r = await client.post("/api/otel/v1/traces", content=b"x", headers={**PB, "Content-Encoding": "br"})
    assert r.status_code == 415


async def test_ingest_rate_limited(client, otel_open, monkeypatch):
    import importlib

    obs_router = importlib.import_module("backend.modules.observability.router")

    monkeypatch.setattr(settings, "agd_otel_ingest_rate", 2)
    monkeypatch.setattr(obs_router, "_limiter", None)
    codes = [(await _post(client)).status_code for _ in range(3)]
    assert codes[:2] == [200, 200]
    assert codes[2] == 429


def _req_for_instance(name: str, trace_byte: bytes, exec_id: str) -> ExportTraceServiceRequest:
    req = _sample_request()
    rs = req.resource_spans[0]
    rs.resource.attributes.append(_kv("agd.instance.name", name))
    for sp in rs.scope_spans[0].spans:
        sp.trace_id = trace_byte * 16
    for kv in rs.scope_spans[0].spans[0].attributes:
        if kv.key == "n8n.execution.id":
            kv.value.string_value = exec_id
    return req


async def test_traces_honor_workspace_scope(client, otel_open, test_db, monkeypatch):
    from backend import config as cfg
    from backend import workspace_records

    cfg.add_instance({"id": "ia", "name": "alpha", "url": "http://a:5678", "api_key": "k"})
    cfg.add_instance({"id": "ib", "name": "beta", "url": "http://b:5678", "api_key": "k"})
    ws = (await workspace_records.create(test_db, org_id="default", name="WS1"))["id"]
    assert cfg.set_instance_workspace("ib", ws)

    assert (await _post(client, _req_for_instance("alpha", bytes([0xA1]), "1"))).status_code == 200
    assert (await _post(client, _req_for_instance("beta", bytes([0xB1]), "2"))).status_code == 200

    fleet = (await client.get("/api/otel/traces?instance_id=all")).json()["traces"]
    assert {t["instance_id"] for t in fleet} == {"ia", "ib"}

    scoped = (await client.get("/api/otel/traces?instance_id=all", headers={"X-AGD-Workspace": ws})).json()
    assert {t["instance_id"] for t in scoped["traces"]} == {"ib"}
    assert (await client.get("/api/otel/traces?instance_id=ia", headers={"X-AGD-Workspace": ws})).status_code == 404
    assert (await client.get(f"/api/otel/traces/{'a1' * 16}", headers={"X-AGD-Workspace": ws})).status_code == 404
    m = (await client.get("/api/otel/metrics?instance_id=all", headers={"X-AGD-Workspace": ws})).json()
    assert m["executions"] == 1
    st = (await client.get("/api/otel/status", headers={"X-AGD-Workspace": ws})).json()
    assert st["span_count"] == 2


async def test_trace_event_names_its_instance(client, otel_open, monkeypatch):
    """The live event carries the instance, so the socket can hold it to that instance's org."""
    from backend import config as cfg
    from backend.modules.observability import ingest

    cfg.add_instance({"id": "ia", "name": "alpha", "url": "http://a:5678", "api_key": "k"})
    sent = []

    async def record(event, data):
        sent.append((event, data))

    monkeypatch.setattr(ingest.manager, "broadcast", record)
    assert (await _post(client, _req_for_instance("alpha", bytes([0xA1]), "1"))).status_code == 200
    traces = [d for e, d in sent if e == "otel:trace"]
    assert traces == [{"instance_id": "ia", "trace_ids": ["a1" * 16], "spans": 2}]


async def test_executions_list_marks_silent(client, monkeypatch):
    from backend.config import add_instance
    from backend.modules.n8n_proxy import client as n8nc
    from backend.modules.observability import storage

    add_instance({"id": "otel-test", "name": "OTel", "url": "http://otel-test", "api_key": "test"})
    await storage.insert_spans([
        {"instance_id": "otel-test", "trace_id": "t1", "span_id": "r",
         "execution_id": "55", "name": "workflow.execute"},
        {"instance_id": "otel-test", "trace_id": "t1", "span_id": "c", "name": "node.execute"},
    ])
    await storage.set_health([{"span_id": "c", "silent": 1, "health_status": "ERROR"}])

    async def fake_list(*a, **k):
        return {"executions": [{"id": "55"}, {"id": "56"}], "next_cursor": ""}

    monkeypatch.setattr(n8nc, "list_executions", fake_list)
    body = (await client.get("/api/n8n/executions")).json()
    flags = {e["id"]: e["silent"] for e in body["executions"]}
    assert flags == {"55": True, "56": False}


async def test_json_ingest_accepts_hex_ids(client, otel_open):
    import json as _json

    payload = {"resourceSpans": [{"scopeSpans": [{"spans": [
        {"traceId": "5b8efff798038103d269b633813fc60c", "spanId": "eee19b7ec3c1b174",
         "name": "workflow.execute", "startTimeUnixNano": "1000", "endTimeUnixNano": "2000",
         "attributes": [{"key": "n8n.execution.id", "value": {"stringValue": "77"}}]},
        {"traceId": "5b8efff798038103d269b633813fc60c", "spanId": "eee19b7ec3c1b175",
         "parentSpanId": "eee19b7ec3c1b174", "name": "node.execute",
         "startTimeUnixNano": "1100", "endTimeUnixNano": "1900"},
    ]}]}]}
    r = await client.post("/api/otel/v1/traces", content=_json.dumps(payload),
                          headers={"Content-Type": "application/json"})
    assert r.status_code == 200
    spans = (await client.get("/api/otel/traces/5b8efff798038103d269b633813fc60c")).json()["spans"]
    assert len(spans) == 2
    child = next(s for s in spans if s["parent_id"])
    assert child["parent_id"] == "eee19b7ec3c1b174"
