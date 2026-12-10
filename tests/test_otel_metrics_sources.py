"""The Observe metrics strip: n8n's own numbers where they exist, traces elsewhere (issue #36).

n8n is a respx stub: Insights at /api/v1/insights/summary, Prometheus at /metrics.
"""

import math
from datetime import datetime, timezone

import httpx
import pytest
import respx
from httpx import Response

from backend import config as cfg
from backend.config import settings
from backend.modules.observability import n8n_numbers
from backend.modules.queues import paths
from tests.test_otel_receiver import _kv, _post, _status_request

N8N = "http://n8n.test:5678"
INSIGHTS = f"{N8N}/api/v1/insights/summary"
METRICS = f"{N8N}/metrics"

# n8n 2.48.6 shape: every figure is {value, deviation, unit}.
INSIGHTS_BODY = {
    "total": {"value": 40, "deviation": None, "unit": "count"},
    "failed": {"value": 4, "deviation": None, "unit": "count"},
    "failureRate": {"value": 0.1, "deviation": None, "unit": "ratio"},
    "timeSaved": {"value": 0, "deviation": None, "unit": "minute"},
    "averageRunTime": {"value": 812.4, "deviation": None, "unit": "millisecond"},
}

HISTOGRAM = """# HELP n8n_workflow_execution_duration_seconds Workflow execution duration in seconds.
# TYPE n8n_workflow_execution_duration_seconds histogram
n8n_workflow_execution_duration_seconds_bucket{le="0.1",status="success",mode="webhook"} 10
n8n_workflow_execution_duration_seconds_bucket{le="0.5",status="success",mode="webhook"} 50
n8n_workflow_execution_duration_seconds_bucket{le="1",status="success",mode="webhook"} 80
n8n_workflow_execution_duration_seconds_bucket{le="+Inf",status="success",mode="webhook"} 80
n8n_workflow_execution_duration_seconds_sum{status="success",mode="webhook"} 40
n8n_workflow_execution_duration_seconds_count{status="success",mode="webhook"} 80
n8n_workflow_execution_duration_seconds_bucket{le="0.1",status="failed",mode="trigger"} 0
n8n_workflow_execution_duration_seconds_bucket{le="0.5",status="failed",mode="trigger"} 10
n8n_workflow_execution_duration_seconds_bucket{le="1",status="failed",mode="trigger"} 10
n8n_workflow_execution_duration_seconds_bucket{le="+Inf",status="failed",mode="trigger"} 20
n8n_workflow_execution_duration_seconds_sum{status="failed",mode="trigger"} 60
n8n_workflow_execution_duration_seconds_count{status="failed",mode="trigger"} 20
n8n_process_start_time_seconds 1795000000
n8n_version_info{version="2.48.6"} 1
"""

N8N_KEYS = ("executions", "errors", "error_rate", "throughput_per_hr", "avg_ms")
TRACE_ONLY = ("silent_failures", "silent_rate", "spend_usd")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(settings, "agd_otel_enabled", True)
    monkeypatch.setattr(settings, "agd_otel_token", "")
    n8n_numbers.clear_cache()
    yield
    n8n_numbers.clear_cache()


@pytest.fixture
async def instance(client):
    """One instance with three traced executions (one failed) in the store."""
    cfg.add_instance({"id": "i1", "name": "alpha", "url": N8N, "api_key": "k"})
    for trace, status in ((0xA1, "success"), (0xA2, "success"), (0xA3, "error")):
        req = _status_request(bytes([trace]) * 16, status, 1)
        req.resource_spans[0].resource.attributes.append(_kv("agd.instance.name", "alpha"))
        assert (await _post(client, req)).status_code == 200
    return "i1"


async def _strip(client, query="instance_id=i1") -> dict:
    return (await client.get(f"/api/otel/metrics?window_hours=24&{query}")).json()


# ── Readers ──────────────────────────────────────────────────────────────────


def test_parse_histogram_sums_label_sets():
    h = paths.parse_histogram(HISTOGRAM, "n8n_workflow_execution_duration_seconds")
    assert h["buckets"] == [(0.1, 10), (0.5, 60), (1.0, 90), (math.inf, 100)]
    assert h["count"] == 100 and h["sum"] == 100
    assert paths.parse_histogram("n8n_version_info 1\n", "n8n_workflow_execution_duration_seconds") is None
    assert paths.parse_gauge(HISTOGRAM, "n8n_process_start_time_seconds") == 1795000000
    assert paths.parse_gauge(HISTOGRAM, "n8n_process_start") is None


def test_histogram_quantile_matches_prometheus():
    buckets = [(0.1, 10), (0.5, 60), (1.0, 90), (math.inf, 100)]
    assert n8n_numbers.histogram_quantile(0.5, buckets) == pytest.approx(0.42)   # 0.1 + 0.4 * (50 - 10) / 50
    assert n8n_numbers.histogram_quantile(0.9, buckets) == pytest.approx(1.0)
    assert n8n_numbers.histogram_quantile(0.95, buckets) == 1.0                  # in +Inf: highest finite bound
    assert n8n_numbers.histogram_quantile(0.5, [(0.1, 0), (math.inf, 0)]) is None
    assert n8n_numbers.histogram_quantile(0.5, []) is None


# ── n8n has the numbers ──────────────────────────────────────────────────────


@respx.mock
async def test_strip_shows_n8n_numbers_and_says_so(client, instance):
    insights = respx.get(INSIGHTS).mock(return_value=Response(200, json=INSIGHTS_BODY))
    respx.get(METRICS).mock(return_value=Response(200, text=HISTOGRAM))
    m = await _strip(client)

    assert (m["executions"], m["errors"], m["error_rate"], m["avg_ms"]) == (40, 4, 0.1, 812.4)
    assert m["throughput_per_hr"] == round(40 / 24, 2)
    assert (m["p50_ms"], m["p95_ms"]) == (420.0, 1000.0)
    for k in (*N8N_KEYS, "p50_ms", "p95_ms"):
        assert m["sources"][k] == "n8n", k
    for k in TRACE_ONLY:
        assert m["sources"][k] == "traces", k
    assert set(m["sources"]) == set(n8n_numbers.STRIP_KEYS)

    # The span-derived set is still there, under its own name.
    assert (m["traces"]["executions"], m["traces"]["errors"]) == (3, 1)
    assert m["traces"]["p50_ms"] == 500.0 and m["traces"]["error_rate"] == round(1 / 3, 4)
    assert m["silent_rate"] == m["traces"]["silent_rate"] == 0.0
    assert m["n8n"]["insights"] == {"available": True}
    since = datetime.fromtimestamp(1795000000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert m["n8n"]["duration"] == {"available": True, "count": 100, "since": since, "avg_ms": 1000.0}

    # Insights was asked for the strip's window.
    q = insights.calls.last.request.url.params
    start, end = (datetime.fromisoformat(q[k].replace("Z", "+00:00")) for k in ("startDate", "endDate"))
    assert (end - start).total_seconds() == 24 * 3600


@respx.mock
async def test_insights_wrapped_in_data_and_cached_for_a_minute(client, instance):
    insights = respx.get(INSIGHTS).mock(return_value=Response(200, json={"data": INSIGHTS_BODY}))
    metrics = respx.get(METRICS).mock(return_value=Response(200, text=HISTOGRAM))
    assert (await _strip(client))["executions"] == 40
    assert (await _strip(client))["executions"] == 40
    assert insights.call_count == 1 and metrics.call_count == 1


@respx.mock
async def test_missing_average_run_time_stays_span_derived(client, instance):
    body = {k: v for k, v in INSIGHTS_BODY.items() if k != "averageRunTime"}
    respx.get(INSIGHTS).mock(return_value=Response(200, json=body))
    respx.get(METRICS).mock(return_value=Response(404))
    m = await _strip(client)
    assert m["sources"]["executions"] == "n8n" and m["sources"]["avg_ms"] == "traces"
    assert m["avg_ms"] == m["traces"]["avg_ms"] == 500.0


# ── Fallback to traces ───────────────────────────────────────────────────────


@pytest.mark.parametrize("answer, reason", [
    (Response(403, json={"message": "Forbidden"}), "HTTP 403"),
    (Response(404), "HTTP 404"),
    (Response(500, text="down"), "HTTP 500"),
    (Response(200, json={"failed": {"value": 1}}), "no total or failed count"),
    (httpx.ConnectError("refused"), "did not answer"),
])
@respx.mock
async def test_insights_unavailable_falls_back_to_traces(client, instance, answer, reason):
    kw = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
    respx.get(INSIGHTS).mock(**kw)
    respx.get(METRICS).mock(return_value=Response(200, text=HISTOGRAM))
    m = await _strip(client)
    assert (m["executions"], m["errors"], m["error_rate"]) == (3, 1, round(1 / 3, 4))
    for k in N8N_KEYS:
        assert m["sources"][k] == "traces", k
    assert m["n8n"]["insights"]["available"] is False and reason in m["n8n"]["insights"]["reason"]
    # The histogram is a separate read and still counts.
    assert m["sources"]["p95_ms"] == "n8n"


@respx.mock
async def test_community_instance_is_not_asked_for_insights(client, instance):
    cfg.update_instance("i1", {"capabilities": {"features": {"insights": False}}})
    insights = respx.get(INSIGHTS).mock(return_value=Response(200, json=INSIGHTS_BODY))
    respx.get(METRICS).mock(return_value=Response(404))
    m = await _strip(client)
    assert not insights.called
    assert m["executions"] == 3 and m["sources"]["executions"] == "traces"
    assert "Community edition" in m["n8n"]["insights"]["reason"]


@pytest.mark.parametrize("answer, reason", [
    (Response(404), "N8N_METRICS=true"),
    (Response(200, text="n8n_version_info 1\n"), "no n8n_workflow_execution_duration_seconds histogram"),
    (Response(200, text=HISTOGRAM.replace(" 10\n", " 0\n").replace(" 50\n", " 0\n").replace(" 80\n", " 0\n")
              .replace(" 20\n", " 0\n")), "histogram is empty"),
    (httpx.ReadTimeout("slow"), "ReadTimeout"),
])
@respx.mock
async def test_no_histogram_keeps_span_latency(client, instance, answer, reason):
    respx.get(INSIGHTS).mock(return_value=Response(200, json=INSIGHTS_BODY))
    kw = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
    respx.get(METRICS).mock(**kw)
    m = await _strip(client)
    assert (m["p50_ms"], m["p95_ms"]) == (500.0, 500.0)
    assert m["sources"]["p50_ms"] == m["sources"]["p95_ms"] == "traces"
    assert m["n8n"]["duration"]["available"] is False and reason in m["n8n"]["duration"]["reason"]
    assert m["sources"]["executions"] == "n8n"


@respx.mock
async def test_metrics_prefix_override_is_honoured(client, instance):
    cfg.update_instance("i1", {"queue": {"metrics_prefix": "lab_"}})
    respx.get(INSIGHTS).mock(return_value=Response(500))
    respx.get(METRICS).mock(return_value=Response(200, text=HISTOGRAM.replace("n8n_", "lab_")))
    m = await _strip(client)
    assert m["sources"]["p95_ms"] == "n8n" and m["p95_ms"] == 1000.0


@pytest.mark.parametrize("query, why", [
    ("instance_id=i1&workflow_id=wf123", "a workflow filter is set"),
    ("instance_id=all", "more than one instance is in scope"),
])
@respx.mock
async def test_per_workflow_and_multi_instance_strips_are_span_derived(client, instance, query, why):
    insights = respx.get(INSIGHTS).mock(return_value=Response(200, json=INSIGHTS_BODY))
    metrics = respx.get(METRICS).mock(return_value=Response(200, text=HISTOGRAM))
    m = await _strip(client, query)
    assert not insights.called and not metrics.called
    assert set(m["sources"].values()) == {"traces"}
    assert m["executions"] == 3 and m["p95_ms"] == 500.0
    assert why in m["n8n"]["insights"]["reason"] and why in m["n8n"]["duration"]["reason"]


# ── Null stays null ──────────────────────────────────────────────────────────


@respx.mock
async def test_no_data_anywhere_is_null_not_zero(client):
    cfg.add_instance({"id": "i1", "name": "alpha", "url": N8N, "api_key": "k"})
    respx.get(INSIGHTS).mock(return_value=Response(403))
    respx.get(METRICS).mock(return_value=Response(404))
    m = await _strip(client)
    assert (m["executions"], m["errors"], m["silent_failures"]) == (0, 0, 0)
    for k in ("error_rate", "silent_rate", "avg_ms", "p50_ms", "p95_ms"):
        assert m[k] is None, k
    assert set(m["sources"].values()) == {"traces"}


def test_apply_keeps_a_null_n8n_figure_null():
    traces = {"window_hours": 24, "executions": 0, "errors": 0, "error_rate": None, "silent_failures": 0,
              "silent_rate": None, "avg_ms": None, "p50_ms": None, "p95_ms": None, "throughput_per_hr": 0.0,
              "spend_usd": 0.0}
    numbers = {"insights": {"available": True, "total": 0, "failed": 0, "failure_rate": None,
                            "average_run_time_ms": None},
               "duration": {"available": False, "reason": "off"}}
    out = n8n_numbers.apply(traces, numbers)
    assert out["executions"] == 0 and out["error_rate"] is None and out["avg_ms"] is None
    assert out["sources"]["error_rate"] == "n8n" and out["sources"]["avg_ms"] == "traces"
