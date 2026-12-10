"""Backfill keeps the execution's real trace id (issue #36).

The golden fixture pair is one execution: its raw payload carries the
traceparent n8n stored, and the real exporter trace carries the same ids.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.modules.n8n_proxy import client as n8n_client
from backend.modules.observability import backfill, cost, health, ingest, storage
from tests.test_otel_receiver import _kv
from tests.test_trace_backfill_paths import _mk_raw, _purge, _trace_count

FIXTURES = Path(__file__).resolve().parent / "fixtures"
RAW = json.loads((FIXTURES / "execution_25173_raw.json").read_text(encoding="utf-8"))
REAL = json.loads((FIXTURES / "trace_25173_real_spans.json").read_text(encoding="utf-8"))
INSTANCE = "eb570e498824919b"

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
SPAN = "00f067aa0ba902b7"
TRACEPARENT = f"00-{TRACE}-{SPAN}-01"


def _with_ctx(raw: dict, traceparent) -> dict:
    return {**raw, "tracingContext": {"traceparent": traceparent}}


@pytest.fixture
def no_enrich(monkeypatch):
    async def _noop(trace_id, raw=None):
        return 0

    monkeypatch.setattr(cost, "enrich_trace", _noop)
    monkeypatch.setattr(health, "enrich_trace_health", _noop)


def _stub_fetch(monkeypatch, payloads: dict):
    async def fake(execution_id, instance_id):
        return payloads.get(str(execution_id), {})

    monkeypatch.setattr(n8n_client, "get_execution_raw_by_instance", fake)


# ── Synthesizer ──────────────────────────────────────────────────────────────


async def test_rebuilt_trace_has_the_ids_n8n_exported():
    rows = await backfill.synthesize(RAW, INSTANCE)
    real_root = next(r for r in REAL if r["name"] == "workflow.execute")
    root = next(r for r in rows if r["name"] == "workflow.execute")
    assert {r["trace_id"] for r in rows} == {real_root["trace_id"]}
    assert (root["span_id"], root["parent_id"]) == (real_root["span_id"], "")
    # Node spans hang off the same parent id as in the exported trace.
    real_parents = {r["parent_id"] for r in REAL if r["name"] == "node.execute"}
    assert {r["parent_id"] for r in rows if r["name"] == "node.execute"} == real_parents == {root["span_id"]}
    assert json.loads(root["attributes_json"])["agd.backfill.traceparent"] == RAW["tracingContext"]["traceparent"]


async def test_node_span_ids_stay_unique_and_deterministic():
    rows = await backfill.synthesize(RAW, INSTANCE)
    ids = [r["span_id"] for r in rows]
    assert len(set(ids)) == len(ids) == 4
    assert rows == await backfill.synthesize(RAW, INSTANCE)


@pytest.mark.parametrize("traceparent", [
    None,
    "",
    "not-a-traceparent",
    f"00-{TRACE}-{SPAN}",                      # no flags
    f"00-{TRACE[:-1]}-{SPAN}-01",              # short trace id
    f"00-{TRACE}-{SPAN}zz-01",                 # long, non-hex span id
    f"00-{'g' * 32}-{SPAN}-01",                # non-hex trace id
    f"00-{'0' * 32}-{SPAN}-01",                # all-zero trace id
    f"00-{TRACE}-{'0' * 16}-01",               # all-zero span id
    f"ff-{TRACE}-{SPAN}-01",                   # forbidden version
    {"nested": "object"},
])
async def test_missing_or_malformed_traceparent_keeps_derived_ids(traceparent):
    raw = _with_ctx(RAW, traceparent)
    rows = await backfill.synthesize(raw, INSTANCE)
    assert {r["trace_id"] for r in rows} == {backfill._trace_id(INSTANCE, "25173")}
    root = next(r for r in rows if r["name"] == "workflow.execute")
    assert "agd.backfill.traceparent" not in json.loads(root["attributes_json"])


async def test_no_tracing_context_at_all_keeps_derived_ids():
    for raw in ({k: v for k, v in RAW.items() if k != "tracingContext"}, {**RAW, "tracingContext": None},
                {**RAW, "tracingContext": "00-x"}):
        rows = await backfill.synthesize(raw, INSTANCE)
        assert rows[0]["trace_id"] == backfill._trace_id(INSTANCE, "25173")


async def test_traceparent_is_read_case_insensitively():
    rows = await backfill.synthesize(_with_ctx(RAW, f"  00-{TRACE.upper()}-{SPAN.upper()}-01 "), INSTANCE)
    assert rows[0]["trace_id"] == TRACE and rows[0]["span_id"] == SPAN


async def test_link_false_keeps_the_traceparent_as_an_attribute():
    rows = await backfill.synthesize(_with_ctx(RAW, TRACEPARENT), INSTANCE, link=False)
    assert rows[0]["trace_id"] == backfill._trace_id(INSTANCE, "25173")
    assert json.loads(rows[0]["attributes_json"])["agd.backfill.traceparent"] == TRACEPARENT


# ── Store ────────────────────────────────────────────────────────────────────


async def test_backfill_stores_the_real_trace_id(client, monkeypatch, no_enrich):
    started = datetime.now(timezone.utc) - timedelta(hours=1)
    _stub_fetch(monkeypatch, {"94001": _with_ctx(_mk_raw("94001", started), TRACEPARENT)})
    derived = backfill._trace_id(INSTANCE, "94001")
    await _purge(TRACE, derived)
    try:
        assert await backfill.backfill_execution("94001", INSTANCE) == 3
        assert await storage.trace_id_for_execution("94001", INSTANCE) == TRACE
        assert await _trace_count(TRACE) == 3 and await _trace_count(derived) == 0
        # A rebuild replaces its own rows and keeps the id.
        assert await backfill.backfill_execution("94001", INSTANCE) == 3
        assert await _trace_count(TRACE) == 3
    finally:
        await _purge(TRACE, derived)


async def test_rebuild_moves_an_older_derived_trace_to_the_real_id(client, monkeypatch, no_enrich):
    started = datetime.now(timezone.utc) - timedelta(hours=1)
    raw = _mk_raw("94002", started)
    derived = backfill._trace_id(INSTANCE, "94002")
    await _purge(TRACE, derived)
    try:
        _stub_fetch(monkeypatch, {"94002": raw})
        assert await backfill.backfill_execution("94002", INSTANCE) == 3
        assert await _trace_count(derived) == 3
        _stub_fetch(monkeypatch, {"94002": _with_ctx(raw, TRACEPARENT)})
        assert await backfill.backfill_execution("94002", INSTANCE) == 3
        assert await _trace_count(derived) == 0 and await _trace_count(TRACE) == 3
    finally:
        await _purge(TRACE, derived)


async def test_second_execution_in_the_same_trace_keeps_a_derived_id(client, monkeypatch, no_enrich):
    # n8n puts a sub-workflow in its parent's trace: same trace id, another span id.
    started = datetime.now(timezone.utc) - timedelta(hours=1)
    parent = _with_ctx(_mk_raw("94010", started), TRACEPARENT)
    child = _with_ctx(_mk_raw("94011", started), f"00-{TRACE}-{'ab' * 8}-01")
    _stub_fetch(monkeypatch, {"94010": parent, "94011": child})
    derived = backfill._trace_id(INSTANCE, "94011")
    await _purge(TRACE, derived, backfill._trace_id(INSTANCE, "94010"))
    try:
        assert await backfill.backfill_execution("94010", INSTANCE) == 3
        assert await backfill.backfill_execution("94011", INSTANCE) == 3
        assert await storage.trace_id_for_execution("94010", INSTANCE) == TRACE
        assert await storage.trace_id_for_execution("94011", INSTANCE) == derived
        assert await _trace_count(TRACE) == 3 and await _trace_count(derived) == 3
        root = next(s for s in await storage.get_trace(derived) if s["name"] == "workflow.execute")
        assert root["attributes"]["agd.backfill.traceparent"] == f"00-{TRACE}-{'ab' * 8}-01"
        # Stable on a re-run: each keeps the trace it has.
        assert await backfill.backfill_execution("94010", INSTANCE) == 3
        assert await backfill.backfill_execution("94011", INSTANCE) == 3
        assert await _trace_count(TRACE) == 3 and await _trace_count(derived) == 3
    finally:
        await _purge(TRACE, derived)


async def test_trace_id_held_by_received_spans_is_not_reused(client, monkeypatch, no_enrich):
    # Received spans of another execution already sit under the trace id.
    started = datetime.now(timezone.utc) - timedelta(hours=1)
    _stub_fetch(monkeypatch, {"94020": _with_ctx(_mk_raw("94020", started), TRACEPARENT)})
    derived = backfill._trace_id(INSTANCE, "94020")
    await _purge(TRACE, derived)
    await storage.insert_spans([{
        "trace_id": TRACE, "span_id": "cc" * 8, "parent_id": "", "instance_id": "another-instance",
        "workflow_id": "wf-caller", "workflow_name": "Caller", "execution_id": "7", "name": "workflow.execute",
        "kind": 1, "start_ns": 1, "end_ns": 2, "status": "OK", "attributes_json": "{}",
    }])
    try:
        assert await backfill.backfill_execution("94020", INSTANCE) == 3
        assert await _trace_count(TRACE) == 1 and await _trace_count(derived) == 3
    finally:
        await _purge(TRACE, derived)


async def test_parallel_run_never_puts_two_executions_in_one_trace(client, monkeypatch, no_enrich):
    now = datetime.now(timezone.utc)
    ids = [f"9403{i}" for i in range(6)]
    payloads = {x: _with_ctx(_mk_raw(x, now - timedelta(minutes=5)), f"00-{TRACE}-{i + 1:016x}-01")
                for i, x in enumerate(ids)}
    _stub_fetch(monkeypatch, payloads)
    listing = [{"id": x, "status": "success", "startedAt": payloads[x]["startedAt"]} for x in ids]

    async def fake_page(inst, cursor="", limit=100):
        return (listing, "")

    monkeypatch.setattr(backfill, "_list_executions_page", fake_page)
    monkeypatch.setattr(backfill, "get_instance_by_id", lambda iid: {"id": INSTANCE, "name": "t"})
    derived = [backfill._trace_id(INSTANCE, x) for x in ids]
    await _purge(TRACE, *derived)
    try:
        summary = await backfill.backfill_instance(INSTANCE)
        assert summary["backfilled"] == 6 and summary["spans"] == 18
        assert await _trace_count(TRACE) == 3
        assert sorted([await _trace_count(d) for d in derived]) == [0, 3, 3, 3, 3, 3]
    finally:
        await _purge(TRACE, *derived)


# ── Ingest precedence ────────────────────────────────────────────────────────


async def test_received_spans_replace_a_rebuilt_trace_with_the_same_id(client, monkeypatch, no_enrich):
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    from backend import config as cfg

    cfg.add_instance({"id": INSTANCE, "name": "linked", "url": "http://n8n.test:5678", "api_key": "k"})
    started = datetime.now(timezone.utc) - timedelta(hours=1)
    _stub_fetch(monkeypatch, {"94040": _with_ctx(_mk_raw("94040", started), TRACEPARENT)})
    await _purge(TRACE)
    try:
        assert await backfill.backfill_execution("94040", INSTANCE) == 3

        # A node span from n8n before 2.44 names no execution; only its trace id ties it to the rebuilt rows.
        req = ExportTraceServiceRequest()
        rs = req.resource_spans.add()
        rs.resource.attributes.append(_kv("agd.instance.name", "linked"))
        sp = rs.scope_spans.add().spans.add()
        sp.trace_id, sp.span_id, sp.parent_span_id = bytes.fromhex(TRACE), b"\x07" * 8, bytes.fromhex(SPAN)
        sp.name, sp.kind = "node.execute", 1
        sp.start_time_unix_nano, sp.end_time_unix_nano = 1_000, 2_000
        assert await ingest.ingest_trace_request(req) == 1

        spans = await storage.get_trace(TRACE)
        assert [(s["span_id"], s["origin"]) for s in spans] == [("07" * 8, "")]

        # The root follows with the span id the rebuilt root held: it is stored, not dropped as a duplicate.
        root = ExportTraceServiceRequest()
        rs = root.resource_spans.add()
        rs.resource.attributes.append(_kv("agd.instance.name", "linked"))
        sp = rs.scope_spans.add().spans.add()
        sp.trace_id, sp.span_id = bytes.fromhex(TRACE), bytes.fromhex(SPAN)
        sp.name, sp.kind = "workflow.execute", 1
        sp.start_time_unix_nano, sp.end_time_unix_nano = 500, 2_500
        sp.attributes.append(_kv("n8n.execution.id", "94040"))
        assert await ingest.ingest_trace_request(root) == 1
        assert {(s["span_id"], s["origin"]) for s in await storage.get_trace(TRACE)} == {(SPAN, ""), ("07" * 8, "")}
    finally:
        await _purge(TRACE)
