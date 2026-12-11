"""HA summary aggregation, shared by the public API route and in-process callers.

Factored out of router.py so the LangGraph triage agent's `fleet_health` tool can
read the same aggregate without an HTTP self-call (and without an API key). The
/api/v1/ha/summary route is a thin auth wrapper around build_ha_summary().
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional


def _parse_ts(value: object) -> Optional[datetime]:
    """An ISO timestamp from progress.json as an aware UTC datetime, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _agent_run_counts(now: Optional[datetime] = None, artifact_root: Optional[Path] = None) -> dict[str, int]:
    """Scan the last three UTC date folders of data/agent-runs/*/progress.json and count by phase.

    Run folders are named by UTC date (`ExecutionContract.resolved_artifact_dir`). The folder only narrows the scan;
    each count reads the timestamps in progress.json:
    - agent_run_count_today: runs whose `started_at` is on today's UTC date
    - agent_run_failed_24h: runs in phase 'failed' or 'killed' that ended (`ended_at`, else `updated_at`)
                            in the last 24 hours
    - in_flight_agent_runs: runs currently in 'init', 'running', or 'evaluating'
    """
    artifact_root = artifact_root or Path("data/agent-runs")
    if not artifact_root.exists():
        return {"agent_run_count_today": 0, "agent_run_failed_24h": 0, "in_flight_agent_runs": 0}

    now = now or datetime.now(timezone.utc)
    today = now.date()
    since = now - timedelta(hours=24)

    today_count = 0
    failed_24h = 0
    in_flight = 0

    in_flight_phases = {"init", "running", "evaluating"}
    failed_phases = {"failed", "killed"}

    for days_back in range(3):
        date_dir = artifact_root / (today - timedelta(days=days_back)).isoformat()
        if not date_dir.exists():
            continue
        for run_dir in date_dir.iterdir():
            if not run_dir.is_dir():
                continue
            progress_path = run_dir / "progress.json"
            if not progress_path.exists():
                continue
            try:
                progress = json.loads(progress_path.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(progress, dict):
                continue

            phase = progress.get("phase", "")
            started = _parse_ts(progress.get("started_at"))
            if started is not None and started.date() == today:
                today_count += 1

            if phase in in_flight_phases:
                in_flight += 1

            if phase in failed_phases:
                ended = _parse_ts(progress.get("ended_at")) or _parse_ts(progress.get("updated_at"))
                if ended is not None and ended >= since:
                    failed_24h += 1

    return {
        "agent_run_count_today": today_count,
        "agent_run_failed_24h": failed_24h,
        "in_flight_agent_runs": in_flight,
    }


async def build_ha_summary(*, include_installation_counts: bool = True) -> dict:
    """Aggregated fleet status: one call, every sensor the HA coordinator needs.

    Returns workflow_count, error_count_24h, last_execution_at, health_status,
    version, three agent-run counts (today's total, failed in 24h, in-flight),
    and the active instance. health_status only reports healthy on a successful
    upstream read; a failed/timed-out n8n call reports degraded so an outage is
    never masked by the workflow_count default (the F6 fix).
    """
    from backend.config import get_active_instance, get_active_instance_id, is_configured
    from backend.modules.errors import collector as err_collector
    from backend.modules.n8n_proxy import client

    active = get_active_instance()
    active_id = get_active_instance_id() or ""

    # Workflow count
    workflow_count = 0
    last_execution_at: Optional[str] = None
    health_status = "unknown"

    if active and is_configured():
        wf_ok = False
        try:
            wf_data = await client.list_workflows(limit=1)
            # n8n returns {data: [...], nextCursor} or {workflows: [...]}
            data_list = wf_data.get("data") or wf_data.get("workflows") or []
            # For count we need a broader call; use the count heuristic from the data shape.
            # NOTE: list_workflows(limit=1) makes this a heuristic — it reports 1 when the
            # instance has many workflows unless the response carries an explicit `count`.
            workflow_count = wf_data.get("count") or len(data_list)
            wf_ok = True
        except Exception:
            pass

        try:
            exec_data = await client.list_executions(limit=1)
            execs = exec_data.get("data") or []
            if execs:
                last_execution_at = execs[0].get("startedAt") or execs[0].get("stoppedAt")
        except Exception:
            pass

        # Only report healthy on a successful upstream read. A failed/timed-out n8n
        # call leaves workflow_count at its 0 default, which previously read as
        # "healthy" (workflow_count >= 0 is always true) and masked the outage.
        health_status = "healthy" if wf_ok else "degraded"

    error_count_24h = await err_collector.get_error_count_24h(active_id or [])
    agent_counts = _agent_run_counts() if include_installation_counts else {}

    return {
        "workflow_count": workflow_count,
        "error_count_24h": error_count_24h,
        "last_execution_at": last_execution_at,
        "health_status": health_status,
        "version": "0.1.0",
        "agent_run_count_today": agent_counts.get("agent_run_count_today"),
        "agent_run_failed_24h": agent_counts.get("agent_run_failed_24h"),
        "in_flight_agent_runs": agent_counts.get("in_flight_agent_runs"),
        "instance": {
            "id": active["id"],
            "name": active["name"],
        } if active else None,
    }
