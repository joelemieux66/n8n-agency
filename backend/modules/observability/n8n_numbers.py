"""n8n's own numbers for the metrics strip.

Totals come from n8n Insights (`GET /api/v1/insights/summary`), run durations
from the `workflow_execution_duration_seconds` histogram on the instance's
`/metrics`. A number n8n does not give stays span-derived. `apply` records the
origin of every number under `sources`.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime, timezone
from typing import Optional

from backend import n8n_capabilities

logger = logging.getLogger(__name__)

N8N = "n8n"
TRACES = "traces"
STRIP_KEYS = (
    "executions", "errors", "error_rate", "throughput_per_hr", "avg_ms",
    "p50_ms", "p95_ms", "silent_failures", "silent_rate", "spend_usd",
)
DURATION_METRIC = "workflow_execution_duration_seconds"
CACHE_SEC = 60.0            # the strip redraws on every trace; n8n is asked once a minute per instance
INSIGHTS_TIMEOUT_SEC = 6.0

# (instance id, window hours) -> (monotonic time read, numbers)
_cache: dict[tuple[str, int], tuple[float, dict]] = {}


def _off(reason: str) -> dict:
    return {"available": False, "reason": reason[:300]}


def not_read(reason: str) -> dict:
    """The shape of `read` when n8n was not asked."""
    return {"insights": _off(reason), "duration": _off(reason)}


def histogram_quantile(q: float, buckets: list[tuple[float, float]]) -> Optional[float]:
    """Prometheus `histogram_quantile` over cumulative buckets: linear inside the bucket.

    A quantile that falls in the +Inf bucket returns the highest finite bound.
    None when the histogram holds no observation.
    """
    if not buckets or buckets[-1][1] <= 0:
        return None
    rank = q * buckets[-1][1]
    lower, below = 0.0, 0.0
    for bound, count in buckets:
        if count >= rank:
            if math.isinf(bound):
                return lower
            if count <= below:
                return bound
            return lower + (bound - lower) * (rank - below) / (count - below)
        lower, below = bound, count
    return lower


async def _insights(inst: dict, window_hours: int) -> dict:
    from backend.modules.insights import consumption

    if n8n_capabilities.feature_available(inst, "insights") is False:
        return _off("the Insights API is not available on this instance (Community edition, an older n8n, "
                    "or an API key without insights:read)")
    end = int(time.time())
    out = await consumption.read_insights_summary(
        inst, end - int(window_hours) * 3600, end, timeout=INSIGHTS_TIMEOUT_SEC
    )
    if out["kind"] != "success":
        return _off(str(out.get("message") or "insights/summary did not answer"))
    return {
        "available": True,
        "total": out["total"],
        "failed": out["failed"],
        "failure_rate": out["failure_rate"],
        "average_run_time_ms": out["average_run_time_ms"],
    }


async def _duration(inst: dict) -> dict:
    from backend.modules.queues import paths as queue_paths

    text, error = await queue_paths.fetch_metrics_text(inst)
    if text is None:
        return _off(error)
    prefix = queue_paths.metrics_prefix(inst)
    hist = queue_paths.parse_histogram(text, prefix + DURATION_METRIC)
    if hist is None:
        return _off(f"/metrics has no {prefix}{DURATION_METRIC} histogram")
    buckets = hist["buckets"]
    if not math.isinf(buckets[-1][0]):
        buckets = [*buckets, (math.inf, float(hist["count"]))]
    p50, p95 = histogram_quantile(0.5, buckets), histogram_quantile(0.95, buckets)
    if p50 is None or p95 is None:
        return _off("the duration histogram is empty: no execution has finished since n8n started")
    count = int(buckets[-1][1])
    started = queue_paths.parse_gauge(text, prefix + "process_start_time_seconds")
    return {
        "available": True,
        "count": count,
        "p50_ms": round(p50 * 1000, 1),
        "p95_ms": round(p95 * 1000, 1),
        "avg_ms": round(hist["sum"] / count * 1000, 1) if count else None,
        # The histogram counts from n8n's process start, not over the strip's window.
        "since": (datetime.fromtimestamp(started, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                  if started and started > 0 else None),
    }


async def _guarded(coro, label: str) -> dict:
    try:
        return await coro
    except Exception as e:  # noqa: BLE001 - the strip falls back to traces, it never fails
        logger.debug("n8n %s read failed: %s", label, e)
        return _off(f"{label} read failed ({type(e).__name__})")


async def read(inst: dict, window_hours: int) -> dict:
    """Insights totals and the duration histogram of one instance. Cached, never raises."""
    key = (str(inst.get("id") or ""), int(window_hours))
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SEC:
        return hit[1]
    insights, duration = await asyncio.gather(
        _guarded(_insights(inst, window_hours), "Insights"), _guarded(_duration(inst), "/metrics")
    )
    out = {"insights": insights, "duration": duration}
    _cache[key] = (time.monotonic(), out)
    return out


def clear_cache() -> None:
    _cache.clear()


def apply(traces: dict, numbers: dict) -> dict:
    """The strip: n8n's number where it exists, the span-derived one elsewhere.

    `sources` maps every number to "n8n" or "traces". `traces` keeps the
    span-derived set and `n8n` says whether each n8n read worked and why not.
    """
    out = dict(traces)
    sources = {k: TRACES for k in STRIP_KEYS}
    insights, duration = numbers["insights"], numbers["duration"]
    hours = int(traces.get("window_hours") or 0)

    if insights.get("available"):
        total, failed = insights["total"], insights["failed"]
        rate = insights["failure_rate"]
        if rate is None:
            rate = round(failed / total, 4) if total else None
        out.update(executions=total, errors=failed, error_rate=rate,
                   throughput_per_hr=round(total / hours, 2) if hours else None)
        for k in ("executions", "errors", "error_rate", "throughput_per_hr"):
            sources[k] = N8N
        if insights["average_run_time_ms"] is not None:
            out["avg_ms"] = round(insights["average_run_time_ms"], 1)
            sources["avg_ms"] = N8N

    if duration.get("available"):
        out.update(p50_ms=duration["p50_ms"], p95_ms=duration["p95_ms"])
        sources["p50_ms"] = sources["p95_ms"] = N8N

    out["sources"] = sources
    out["n8n"] = {
        "insights": {k: insights[k] for k in ("available", "reason") if k in insights},
        "duration": {k: duration[k] for k in ("available", "reason", "count", "since", "avg_ms") if k in duration},
    }
    out["traces"] = {k: traces.get(k) for k in STRIP_KEYS}
    return out
