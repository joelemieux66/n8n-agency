"""Every number the detectors fire on, with the reason it has that value.

Values match Manifest's DETECTOR_VERSION 3 so the two products agree on what a
finding is. The evidence card repeats each one back to the operator.
"""

DETECTOR_VERSION = 3

# Trailing full UTC days a window may reach back. Today is never in a window.
WINDOW_DAYS = 35
# Covered days with runs before a baseline exists: two of every weekday.
MIN_COVERED_BASELINE_DAYS = 14
# Below this the arithmetic is noise; a nightly export produces no finding on purpose.
MIN_RUNS_PER_DAY = 5
SAME_WEEKDAY_MIN_SAMPLES = 3
# A day at or under this share of its expectation is collapsed.
COLLAPSE_RATIO = 0.2
# Quiet days needed before "stopped running" fires, by expected daily volume.
DROP_DAYS_BY_EXPECTED = ((100, 1), (20, 2), (5, 3))
DROP_HIGH_MIN_EXPECTED = 20
DROP_BASELINE_EVALUATION_DAYS = max(days for _, days in DROP_DAYS_BY_EXPECTED)

FAILURE_WINDOW_DAYS = 3
FAILURE_MIN_RUNS = 20
FAILURE_MIN_FAILURES = 5
FAILURE_MAD_MULTIPLIER = 4
FAILURE_MIN_ABSOLUTE_RISE = 0.05
FAILURE_HIGH_DELTA = 0.25
FAILURE_MEDIUM_DELTA = 0.1

SPIKE_MULTIPLIER = 4
SPIKE_MAD_MULTIPLIER = 3
SPIKE_MIN_RUNS = 50
SPIKE_HIGH_MULTIPLE = 10
SPIKE_MEDIUM_MULTIPLE = 4

USUAL_RANGE_MAD_MULTIPLIER = 2

# Keeps failing: absolute thresholds, persistence required.
CHRONIC_WINDOW_DAYS = 7
CHRONIC_LOOKBACK_DAYS = 28
CHRONIC_MIN_RUNS = 20
CHRONIC_RATE_MIN = 0.1
CHRONIC_RATE_HIGH = 0.25
CHRONIC_DAYS_MIN = 4
CHRONIC_DAILY_FAILURES_MIN = 15
CHRONIC_FAILURES_MIN = 100
CHRONIC_FAILURES_HIGH = 500

SNOOZE_MIN_DAYS = 1
SNOOZE_MAX_DAYS = 30
SNOOZE_REASONS = ("expected", "fix_planned", "not_important")

SEVERITY_WEIGHT = {"high": 3, "medium": 2, "low": 1}

KINDS = ("volume_drop", "failure_rate_shift", "volume_spike", "chronic_failures")
LABELS = {
    "volume_drop": "Stopped running",
    "failure_rate_shift": "Failing more",
    "volume_spike": "Running hot",
    "chronic_failures": "Keeps failing",
}

# Execution modes: the production bucket is what n8n Insights counts.
PRODUCTION_MODES = frozenset({"cli", "error", "evaluation", "retry", "trigger", "webhook"})
SUBWORKFLOW_MODES = frozenset({"integrated"})

# How often the scan may run after a flush, measured from the last terminal run.
SCAN_MIN_INTERVAL_SEC = 3600
# Rollups older than this are swept as the scan's last step.
ROLLUP_RETENTION_DAYS = 400
# Days of events re-aggregated on every scan (events retention is 30 days).
ROLLUP_REBUILD_DAYS = 3
# Days a first backfill walks back over /executions.
BACKFILL_DAYS = WINDOW_DAYS
