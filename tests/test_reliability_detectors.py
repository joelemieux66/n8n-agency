"""Reliability detectors: pure arithmetic against synthetic daily series."""

from datetime import date

from backend.modules.reliability import constants as C
from backend.modules.reliability.detectors import (
    DetectorInput,
    detect_all,
    detect_chronic_failures,
    detect_failure_rate_shift,
    detect_volume_drop,
    detect_volume_spike,
    judge_source_volume,
)
from backend.modules.reliability.rollup import bucket_for_mode
from backend.modules.reliability.series import DailyPoint, day_number, utc_weekday

TODAY = day_number(date(2026, 9, 28))


def steady(runs=50, failures=1, days=C.WINDOW_DAYS, today=TODAY, overrides=None):
    """A covered, steady series ending yesterday; overrides are {day_offset_from_today: (runs, failures)}."""
    points = []
    coverage = set()
    overrides = overrides or {}
    for back in range(1, days + 1):
        d = today - back
        coverage.add(d)
        r, f = overrides.get(back, (runs, failures))
        points.append(DailyPoint(d, r, f))
    return points, coverage


def inp(points, coverage, active=True, today=TODAY):
    return DetectorInput(points=points, coverage=coverage, active=active, today=today)


def test_weekday_matches_javascript_epoch_convention():
    assert utc_weekday(day_number(date(1970, 1, 1))) == 4  # Thursday
    assert utc_weekday(day_number(date(2026, 9, 27))) == 0  # Sunday


def test_mode_buckets():
    assert bucket_for_mode("trigger") == "production"
    assert bucket_for_mode("integrated") == "subworkflow"
    assert bucket_for_mode("manual") == "excluded"
    assert bucket_for_mode(None) == "excluded"


def test_steady_series_is_not_a_finding():
    points, coverage = steady()
    assert detect_all(inp(points, coverage), None) == []


def test_volume_drop_fires_after_one_quiet_day_at_high_volume():
    points, coverage = steady(runs=120, overrides={1: (0, 0)})
    f = detect_volume_drop(inp(points, coverage), None)
    assert f is not None and f.kind == "volume_drop" and f.severity == "high"
    assert f.evidence["days"][0]["runs"] == 0 and f.evidence["days"][0]["expected"] == 120


def test_volume_drop_needs_three_quiet_days_at_low_volume():
    points, coverage = steady(runs=8, overrides={1: (0, 0), 2: (0, 0)})
    assert detect_volume_drop(inp(points, coverage), None) is None
    points, coverage = steady(runs=8, overrides={1: (0, 0), 2: (0, 0), 3: (0, 0)})
    f = detect_volume_drop(inp(points, coverage), None)
    assert f is not None and f.severity == "medium"


def test_volume_drop_is_fatal_on_an_uncovered_day_and_never_on_a_deactivated_workflow():
    points, coverage = steady(runs=120, overrides={1: (0, 0)})
    assert detect_volume_drop(inp(points, coverage, active=False), None) is None
    coverage.discard(TODAY - 1)
    assert detect_volume_drop(inp(points, coverage), None) is None


def test_source_collapse_suppresses_volume_drop():
    points, coverage = steady(runs=120, overrides={1: (0, 0)})
    judgement = judge_source_volume(points, coverage, TODAY)
    assert judgement["state"] == "collapsed"
    assert detect_volume_drop(inp(points, coverage), judgement["warning"]) is None


def test_failure_rate_shift_fires_on_a_pooled_rise():
    points, coverage = steady(runs=100, failures=2, overrides={1: (100, 40), 2: (100, 40), 3: (100, 40)})
    f = detect_failure_rate_shift(inp(points, coverage))
    assert f is not None and f.severity == "high"
    assert round(f.evidence["rate"], 2) == 0.4 and round(f.evidence["baseline_rate"], 2) == 0.02


def test_failure_rate_shift_drops_uncovered_days_but_keeps_floors():
    points, coverage = steady(runs=100, failures=2, overrides={1: (100, 40), 2: (100, 40), 3: (100, 40)})
    coverage.discard(TODAY - 1)
    coverage.discard(TODAY - 2)
    f = detect_failure_rate_shift(inp(points, coverage))
    assert f is not None and f.evidence["runs"] == 100


def test_volume_spike_fires_at_four_times_expectation():
    points, coverage = steady(runs=30, overrides={1: (150, 1)})
    f = detect_volume_spike(inp(points, coverage))
    assert f is not None and f.severity == "medium" and f.evidence["multiple"] == 5
    points, coverage = steady(runs=30, overrides={1: (400, 1)})
    assert detect_volume_spike(inp(points, coverage)).severity == "high"


def test_spike_needs_fifty_runs():
    points, coverage = steady(runs=6, overrides={1: (40, 0)})
    assert detect_volume_spike(inp(points, coverage)) is None


def test_chronic_failures_needs_persistence_not_one_storm():
    points, coverage = steady(runs=100, failures=30)
    f = detect_chronic_failures(inp(points, coverage))
    assert f is not None and f.severity == "high" and f.evidence["fired_by"] == "both"
    assert f.evidence["since_day"] is None  # streak reaches the 28-day lookback
    storm, coverage = steady(runs=100, failures=2, overrides={1: (100, 400)})
    assert detect_chronic_failures(inp(storm, coverage)) is None


def test_chronic_since_day_stops_at_an_uncovered_day():
    points, coverage = steady(runs=100, failures=30)
    coverage.discard(TODAY - 10)
    f = detect_chronic_failures(inp(points, coverage))
    assert f is not None and f.evidence["since_day"] == TODAY - 9


def test_chronic_needs_seven_covered_days():
    points, coverage = steady(runs=100, failures=30)
    coverage.discard(TODAY - 3)
    assert detect_chronic_failures(inp(points, coverage)) is None


def test_two_facts_are_two_findings_sorted_by_severity_then_score():
    points, coverage = steady(runs=100, failures=30, overrides={1: (100, 80), 2: (100, 80), 3: (100, 80)})
    found = detect_all(inp(points, coverage), None)
    kinds = [f.kind for f in found]
    assert "chronic_failures" in kinds and "failure_rate_shift" in kinds
    weights = [C.SEVERITY_WEIGHT[f.severity] for f in found]
    assert weights == sorted(weights, reverse=True)


def test_thin_history_produces_nothing():
    points, coverage = steady(runs=120, days=10, overrides={1: (0, 0)})
    assert detect_all(inp(points, coverage), None) == []
