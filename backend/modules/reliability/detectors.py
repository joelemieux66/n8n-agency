"""Whether a series IS a finding, and how severe. Pure; every number is in constants.

Port of Manifest's anomaly-detectors (DETECTOR_VERSION 3). Kinds are independent:
a workflow can carry all four at once.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

from backend.modules.reliability import constants as C
from backend.modules.reliability.series import (
    DailyPoint,
    baseline_daily_rates,
    compute_baseline,
    covered_days,
    expected_runs_on,
    index_by_day,
    mad,
    median,
    on_basis,
    pooled_failure_rate,
    resolve_day,
    resolve_window,
    usual_range,
)


@dataclass
class DetectorInput:
    points: list[DailyPoint]
    coverage: set[int]
    active: bool
    today: int
    pool_buckets: bool = True


@dataclass
class Finding:
    kind: str
    severity: str
    magnitude: float
    evidence: dict[str, Any]
    window_start: int
    window_end: int
    score: float = field(default=0.0)


def _plain(d: DailyPoint) -> dict:
    return {"utc_day": d.utc_day, "runs": d.runs, "failures": d.failures}


def drop_window_days_for(expected: float) -> Optional[int]:
    for min_expected, days in C.DROP_DAYS_BY_EXPECTED:
        if expected >= min_expected:
            return days
    return None


def is_collapsed_day(runs: int, expected: float) -> bool:
    return expected > 0 and runs <= C.COLLAPSE_RATIO * expected


def judge_source_volume(source_daily: list[DailyPoint], coverage: set[int], today: int) -> dict:
    """The instance's own summed series, one evaluation day wide.

    {'state': 'collapsed', 'warning': {...}} suppresses every volume_drop under it.
    """
    by_day = index_by_day(source_daily)
    baseline = compute_baseline(by_day, coverage, today, 1)
    if not baseline.eligible:
        return {"state": "unjudged"}
    last = today - 1
    day = resolve_day(by_day, coverage, last)
    if day is None:
        return {"state": "unjudged"}
    expected = expected_runs_on(baseline, last)
    if not is_collapsed_day(day.runs, expected):
        return {"state": "normal"}
    return {"state": "collapsed", "warning": {"utc_day": last, "counted_runs": day.runs, "expected": expected}}


def _last_run_day_within(points: list[DailyPoint], first: int, last: int) -> Optional[int]:
    latest = None
    for p in points:
        if first <= p.utc_day <= last and p.runs > 0 and (latest is None or p.utc_day > latest):
            latest = p.utc_day
    return latest


def detect_volume_drop(inp: DetectorInput, source_collapse: Optional[dict]) -> Optional[Finding]:
    """Every day of the window at or under 20 % of expectation. Fatal on an uncovered day."""
    if not inp.active or source_collapse is not None:
        return None
    by_day = index_by_day(inp.points)
    baseline = compute_baseline(by_day, inp.coverage, inp.today, C.DROP_BASELINE_EVALUATION_DAYS)
    if not baseline.eligible:
        return None
    last = inp.today - 1
    expected_last = expected_runs_on(baseline, last)
    window_days = drop_window_days_for(expected_last)
    if window_days is None:
        return None
    start = inp.today - window_days
    days = []
    magnitude = 0.0
    all_zero = True
    for day in resolve_window(by_day, inp.coverage, start, last):
        if day is None:
            return None
        expected = expected_runs_on(baseline, day.utc_day)
        if not is_collapsed_day(day.runs, expected):
            return None
        days.append({**_plain(day), "expected": expected})
        magnitude += max(0.0, expected - day.runs)
        if day.runs > 0:
            all_zero = False
    severity = "high" if all_zero and expected_last >= C.DROP_HIGH_MIN_EXPECTED else "medium"
    evidence = {
        "kind": "volume_drop",
        "days": days,
        "baseline_median": baseline.median_runs,
        "usual_range": usual_range(baseline.median_runs, baseline.mad_runs),
        "active": inp.active,
        "last_run_day": _last_run_day_within(inp.points, inp.today - C.WINDOW_DAYS, last),
    }
    return Finding("volume_drop", severity, magnitude, evidence, start, last)


def _basis(inp: DetectorInput, days: list[DailyPoint]) -> dict:
    raw = index_by_day(inp.points)
    prod = sum((raw.get(d.utc_day) or DailyPoint(d.utc_day)).runs for d in days)
    sub = sum((raw.get(d.utc_day) or DailyPoint(d.utc_day)).sub_runs for d in days) if inp.pool_buckets else 0
    return {"production_runs": prod, "subworkflow_runs": sub, "pooled": inp.pool_buckets}


def detect_failure_rate_shift(inp: DetectorInput) -> Optional[Finding]:
    """The pooled 3-day failure rate cleared its baseline bar. Uncovered days are dropped."""
    by_day = index_by_day(on_basis(inp.points, inp.pool_buckets))
    baseline = compute_baseline(by_day, inp.coverage, inp.today, C.FAILURE_WINDOW_DAYS)
    if not baseline.eligible:
        return None
    start = inp.today - C.FAILURE_WINDOW_DAYS
    last = inp.today - 1
    days = covered_days(resolve_window(by_day, inp.coverage, start, last))
    runs = sum(d.runs for d in days)
    failures = sum(d.failures for d in days)
    if runs < C.FAILURE_MIN_RUNS or failures < C.FAILURE_MIN_FAILURES:
        return None
    rate = pooled_failure_rate(days)
    if rate is None:
        return None
    rates = baseline_daily_rates(baseline)
    baseline_rate = median(rates) or 0.0
    deviation = mad(rates) or 0.0
    threshold = baseline_rate + max(C.FAILURE_MAD_MULTIPLIER * deviation, C.FAILURE_MIN_ABSOLUTE_RISE)
    if rate < threshold:
        return None
    delta = rate - baseline_rate
    severity = "high" if delta >= C.FAILURE_HIGH_DELTA else "medium" if delta >= C.FAILURE_MEDIUM_DELTA else "low"
    evidence = {
        "kind": "failure_rate_shift",
        "basis": _basis(inp, days),
        "days": [{**_plain(d), "rate": None if d.runs == 0 else d.failures / d.runs} for d in days],
        "rate": rate,
        "threshold": threshold,
        "baseline_rate": baseline_rate,
        "usual_range": usual_range(baseline_rate, deviation, 0.0, 1.0),
        "runs": runs,
        "failures": failures,
        "window_runs_per_day": runs / len(days),
        "baseline_runs_per_day": baseline.median_runs,
        "top_error_keys": [],
        "callers": [],
    }
    return Finding("failure_rate_shift", severity, max(0.0, failures - baseline_rate * runs), evidence, start, last)


def spike_severity(multiple: float) -> str:
    if multiple >= C.SPIKE_HIGH_MULTIPLE:
        return "high"
    if multiple >= C.SPIKE_MEDIUM_MULTIPLE:
        return "medium"
    return "low"


def detect_volume_spike(inp: DetectorInput) -> Optional[Finding]:
    """The last full day at or above 4x expectation and at least 50 runs."""
    by_day = index_by_day(inp.points)
    baseline = compute_baseline(by_day, inp.coverage, inp.today, 1)
    if not baseline.eligible:
        return None
    last = inp.today - 1
    day = resolve_day(by_day, inp.coverage, last)
    if day is None or day.runs < C.SPIKE_MIN_RUNS:
        return None
    expected = expected_runs_on(baseline, last)
    if expected <= 0:
        return None
    bar = max(C.SPIKE_MULTIPLIER * expected, expected + C.SPIKE_MAD_MULTIPLIER * baseline.mad_runs)
    if day.runs < bar:
        return None
    multiple = day.runs / expected
    failure_rate = day.failures / day.runs
    baseline_failure_rate = pooled_failure_rate(baseline.days) or 0.0
    evidence = {
        "kind": "volume_spike",
        "day": _plain(day),
        "expected": expected,
        "multiple": multiple,
        "baseline_median": baseline.median_runs,
        "usual_range": usual_range(baseline.median_runs, baseline.mad_runs),
        "failure_rate": failure_rate,
        "baseline_failure_rate": baseline_failure_rate,
        "failure_rate_moved": abs(failure_rate - baseline_failure_rate) >= C.FAILURE_MIN_ABSOLUTE_RISE,
    }
    return Finding("volume_spike", spike_severity(multiple), day.runs - expected, evidence, last, last)


def _chronic_daily_form(day: DailyPoint, fired_by: str) -> bool:
    by_rate = day.runs > 0 and day.failures / day.runs >= C.CHRONIC_RATE_MIN
    by_volume = day.failures >= C.CHRONIC_DAILY_FAILURES_MIN
    if fired_by == "rate":
        return by_rate
    if fired_by == "volume":
        return by_volume
    return by_rate and by_volume


def _chronic_since_day(by_day, coverage: set[int], today: int, fired_by: str) -> Optional[int]:
    last = today - 1
    streak_start = None
    for day in range(last, today - C.CHRONIC_WINDOW_DAYS - 1, -1):
        p = resolve_day(by_day, coverage, day)
        if p is not None and _chronic_daily_form(p, fired_by):
            streak_start = day
            break
    if streak_start is None:
        return None
    oldest = streak_start
    for day in range(streak_start - 1, today - C.CHRONIC_LOOKBACK_DAYS - 1, -1):
        p = resolve_day(by_day, coverage, day)
        if p is None:
            return oldest
        if p.runs == 0:
            continue
        if not _chronic_daily_form(p, fired_by):
            return oldest
        oldest = day
    return None


def detect_chronic_failures(inp: DetectorInput) -> Optional[Finding]:
    """Chronically bad against fixed thresholds; needs 7 covered days and persistence."""
    by_day = index_by_day(on_basis(inp.points, inp.pool_buckets))
    start = inp.today - C.CHRONIC_WINDOW_DAYS
    last = inp.today - 1
    days: list[DailyPoint] = []
    for day in resolve_window(by_day, inp.coverage, start, last):
        if day is None:
            return None
        days.append(day)
    runs = failures = rate_days = volume_days = days_with_runs = 0
    for d in days:
        runs += d.runs
        failures += d.failures
        if d.runs == 0:
            continue
        days_with_runs += 1
        if d.failures / d.runs >= C.CHRONIC_RATE_MIN:
            rate_days += 1
        if d.failures >= C.CHRONIC_DAILY_FAILURES_MIN:
            volume_days += 1
    if runs < C.CHRONIC_MIN_RUNS:
        return None
    rate = failures / runs
    rate_fired = rate >= C.CHRONIC_RATE_MIN and rate_days >= C.CHRONIC_DAYS_MIN
    volume_fired = failures >= C.CHRONIC_FAILURES_MIN and volume_days >= C.CHRONIC_DAYS_MIN
    if not rate_fired and not volume_fired:
        return None
    fired_by = "both" if rate_fired and volume_fired else "rate" if rate_fired else "volume"
    high = (rate_fired and rate >= C.CHRONIC_RATE_HIGH) or (volume_fired and failures >= C.CHRONIC_FAILURES_HIGH)
    evidence = {
        "kind": "chronic_failures",
        "rate": rate,
        "runs": runs,
        "failures": failures,
        "rate_days": rate_days,
        "volume_days": volume_days,
        "days_with_runs": days_with_runs,
        "fired_by": fired_by,
        "since_day": _chronic_since_day(by_day, inp.coverage, inp.today, fired_by),
        "basis": _basis(inp, days),
        "estate_share": None,
        "top_error_keys": [],
        "callers": [],
    }
    return Finding("chronic_failures", "high" if high else "medium", float(failures), evidence, start, last)


def score(severity: str, magnitude: float) -> float:
    return C.SEVERITY_WEIGHT[severity] * math.log10(1 + max(0.0, magnitude))


def detect_all(inp: DetectorInput, source_collapse: Optional[dict]) -> list[Finding]:
    """Every kind, scored, sorted by severity then score. The score orders; it is never a quantity."""
    found = [
        f
        for f in (
            detect_volume_drop(inp, source_collapse),
            detect_failure_rate_shift(inp),
            detect_volume_spike(inp),
            detect_chronic_failures(inp),
        )
        if f is not None
    ]
    for f in found:
        f.score = score(f.severity, f.magnitude)
    found.sort(key=lambda f: (-C.SEVERITY_WEIGHT[f.severity], -f.score))
    return found
