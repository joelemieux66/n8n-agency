"""Daily-series arithmetic: medians, MAD, baselines, coverage-aware windows. Pure."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Iterable, Mapping, Optional

from backend.modules.reliability import constants as C

EPOCH = date(1970, 1, 1).toordinal()


def day_number(d: date) -> int:
    """UTC day as days since 1970-01-01."""
    return d.toordinal() - EPOCH


def day_from_number(n: int) -> date:
    return date.fromordinal(n + EPOCH)


def today_utc_day(now: Optional[datetime] = None) -> int:
    moment = now or datetime.now(timezone.utc)
    return day_number(moment.astimezone(timezone.utc).date())


def utc_weekday(utc_day: int) -> int:
    """0 = Sunday, matching JavaScript's Date.getUTCDay for epoch-day numbers."""
    return ((utc_day + 4) % 7 + 7) % 7


@dataclass(frozen=True)
class DailyPoint:
    utc_day: int
    runs: int = 0
    failures: int = 0
    sub_runs: int = 0
    sub_failures: int = 0


def empty_point(utc_day: int) -> DailyPoint:
    return DailyPoint(utc_day)


def on_basis(points: Iterable[DailyPoint], pooled: bool) -> list[DailyPoint]:
    """Pool the sub-workflow bucket into the production one, or keep production only."""
    if not pooled:
        return list(points)
    return [DailyPoint(p.utc_day, p.runs + p.sub_runs, p.failures + p.sub_failures) for p in points]


def index_by_day(points: Iterable[DailyPoint]) -> dict[int, DailyPoint]:
    return {p.utc_day: p for p in points}


def resolve_day(by_day: Mapping[int, DailyPoint], coverage: set[int], day: int) -> Optional[DailyPoint]:
    """A covered day without a row is zero; an uncovered day is None (unknown)."""
    if day not in coverage:
        return None
    return by_day.get(day) or empty_point(day)


def resolve_window(by_day: Mapping[int, DailyPoint], coverage: set[int], start: int, end: int) -> list:
    return [resolve_day(by_day, coverage, d) for d in range(start, end + 1)]


def covered_days(window: Iterable[Optional[DailyPoint]]) -> list[DailyPoint]:
    return [d for d in window if d is not None]


def median(values: list[float]) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    if len(s) % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2


def mad(values: list[float]) -> Optional[float]:
    centre = median(values)
    if centre is None:
        return None
    return median([abs(v - centre) for v in values])


def usual_range(centre: float, deviation: float, lo: float = 0.0, hi: Optional[float] = None) -> dict:
    spread = C.USUAL_RANGE_MAD_MULTIPLIER * deviation
    low = max(lo, centre - spread)
    high = centre + spread if hi is None else min(hi, centre + spread)
    return {"low": low, "high": high}


@dataclass
class Baseline:
    days: list[DailyPoint]
    active_day_count: int
    median_runs: float
    mad_runs: float
    eligible: bool
    first_day: int
    last_day: int


def compute_baseline(
    by_day: Mapping[int, DailyPoint], coverage: set[int], today: int, evaluation_days: int
) -> Baseline:
    first = today - C.WINDOW_DAYS
    last = today - 1 - evaluation_days
    days = covered_days(resolve_window(by_day, coverage, first, last))
    runs = [float(d.runs) for d in days]
    med = median(runs) or 0.0
    dev = mad(runs) or 0.0
    active = sum(1 for d in days if d.runs > 0)
    return Baseline(
        days=days,
        active_day_count=active,
        median_runs=med,
        mad_runs=dev,
        eligible=active >= C.MIN_COVERED_BASELINE_DAYS and med >= C.MIN_RUNS_PER_DAY,
        first_day=first,
        last_day=last,
    )


def expected_runs_on(baseline: Baseline, day: int) -> float:
    """Same-weekday median when there are enough samples, else the baseline median."""
    wd = utc_weekday(day)
    same = [float(p.runs) for p in baseline.days if utc_weekday(p.utc_day) == wd]
    if len(same) >= C.SAME_WEEKDAY_MIN_SAMPLES:
        m = median(same)
        return baseline.median_runs if m is None else m
    return baseline.median_runs


def pooled_failure_rate(days: Iterable[DailyPoint]) -> Optional[float]:
    runs = failures = 0
    for d in days:
        runs += d.runs
        failures += d.failures
    return None if runs == 0 else failures / runs


def baseline_daily_rates(baseline: Baseline) -> list[float]:
    return [d.failures / d.runs for d in baseline.days if d.runs > 0]
