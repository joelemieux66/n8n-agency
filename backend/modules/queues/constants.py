"""Every threshold and name the queues module uses, with its reason."""

from __future__ import annotations

import os

# Collector cadence, AGD_QUEUE_TICK_SEC (default 5 s, floor 1 s). Redis and worker readiness are live at
# this rate; counts read from a main's /metrics only move as often as that main refreshes them
# (N8N_METRICS_QUEUE_METRICS_INTERVAL, 20 s by default).
TICK_SEC = max(1.0, float(os.environ.get("AGD_QUEUE_TICK_SEC", "5") or 5))
PATH_RETRY_SEC = 60.0             # a source that failed is left alone this long
LOCK_KEY = 0x51554555  # "QUEU"
SAMPLE_TIMEOUT_SEC = 5.0

# Retention of raw samples. 5 s ticks for 7 days is ~120k rows per instance per path.
RETENTION_DAYS = max(1, int(os.environ.get("AGD_QUEUE_SAMPLES_RETENTION_DAYS", "7") or 7))

# n8n names (verified against n8n master, 2026-10-15).
METRIC_PREFIX_DEFAULT = "n8n_"
METRIC_SUFFIXES = {
    "waiting": "scaling_mode_queue_jobs_waiting",
    "active": "scaling_mode_queue_jobs_active",
    "completed": "scaling_mode_queue_jobs_completed",
    "failed": "scaling_mode_queue_jobs_failed",
}
BULL_PREFIX_DEFAULT = "bull"       # QUEUE_BULL_PREFIX
QUEUE_NAME = "jobs"                # DEFAULT_QUEUE_NAME in n8n's scaling service
BULL_KEYS = {                      # Bull (not BullMQ): lists for wait/active, sorted sets for the rest
    "waiting": ("LLEN", "wait"),
    "active": ("LLEN", "active"),
    "delayed": ("ZCARD", "delayed"),
    "failed": ("ZCARD", "failed"),
    "completed": ("ZCARD", "completed"),
}
WORKER_HEALTH_PORT = 5678          # QUEUE_HEALTH_CHECK_PORT in env_for and both stack packages

# Alert conditions. Duration-gated so one sample never opens an incident.
BACKLOG_MIN = 50                   # a queue this deep is more than one worker's concurrency
BACKLOG_SUSTAINED_SEC = 300
STARVED_SUSTAINED_SEC = 120        # waiting > 0, active == 0, a worker ready: nothing is moving
ALERT_KIND = "queue"

SOURCES = ("metrics", "redis", "worker")
