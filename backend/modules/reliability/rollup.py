"""Build the per-workflow daily history: from pushed events, or from n8n's /executions.

Both paths write the same rollup and coverage rows, so the detectors never know
which one fed them.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from backend.database import get_db
from backend.modules.n8n_proxy import client as n8n_client
from backend.modules.reliability import constants as C
from backend.modules.reliability import store

logger = logging.getLogger(__name__)

SUCCESS_EVENTS = ("n8n.workflow.success",)
FAILURE_EVENTS = ("n8n.workflow.failed", "n8n.workflow.crashed")


def bucket_for_mode(mode: Optional[str]) -> str:
    """production | subworkflow | excluded. An absent mode is not counted."""
    if not mode:
        return "excluded"
    if mode in C.PRODUCTION_MODES:
        return "production"
    if mode in C.SUBWORKFLOW_MODES:
        return "subworkflow"
    return "excluded"


async def rebuild_from_events(days: int = C.ROLLUP_REBUILD_DAYS) -> dict[str, int]:
    """Re-aggregate the last `days` UTC days of n8n_events into rollups and coverage."""
    db = await get_db()
    day_expr = """(CASE WHEN ts ~ '^\\d{4}-\\d{2}-\\d{2}T' THEN (ts::timestamptz AT TIME ZONE 'UTC')
                        ELSE received_at::timestamp END)::date"""
    since = f"-{int(days)} days"
    rows = await db.fetch(
        f"""SELECT instance_id, workflow_id, {day_expr} AS utc_day, event_name,
                   payload_json::jsonb ->> 'mode' AS mode,
                   MAX(payload_json::jsonb ->> 'workflowName') AS workflow_name,
                   COUNT(*) AS n
            FROM n8n_events
            WHERE event_name = ANY(?) AND received_at >= agd_now(?)
            GROUP BY instance_id, workflow_id, utc_day, event_name, mode""",
        (list(SUCCESS_EVENTS + FAILURE_EVENTS), since),
    )
    agg: dict[tuple, dict[str, Any]] = {}
    for r in rows:
        bucket = bucket_for_mode(r["mode"])
        if bucket == "excluded" or not r["workflow_id"]:
            continue
        key = (r["instance_id"], r["workflow_id"], r["utc_day"])
        a = agg.setdefault(key, defaultdict(int))
        a["workflow_name"] = r["workflow_name"] or a.get("workflow_name") or ""
        n = int(r["n"])
        ok = r["event_name"] in SUCCESS_EVENTS
        if bucket == "production":
            a["runs"] += n
            a["successes" if ok else "failures"] += n
        else:
            a["sub_runs"] += n
            a["sub_successes" if ok else "sub_failures"] += n
    rollups = [{"instance_id": k[0], "workflow_id": k[1], "utc_day": k[2], **v} for k, v in agg.items()]

    cov_rows = await db.fetch(
        f"""SELECT instance_id, {day_expr} AS utc_day, COUNT(*) AS received
            FROM n8n_events WHERE received_at >= agd_now(?)
            GROUP BY instance_id, utc_day""",
        (since,),
    )
    counted: dict[tuple, int] = defaultdict(int)
    for r in rollups:
        counted[(r["instance_id"], r["utc_day"])] += r.get("runs", 0)
    coverage = [
        {"instance_id": r["instance_id"], "utc_day": r["utc_day"], "events_received": int(r["received"]),
         "counted_runs": counted.get((r["instance_id"], r["utc_day"]), 0), "source": "push"}
        for r in cov_rows
    ]
    await store.upsert_rollups(rollups)
    await store.upsert_coverage(coverage)
    return {"rollups": len(rollups), "coverage": len(coverage)}


def _parse_iso(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s)
    except ValueError:
        return None


async def poll_instance(inst: dict, since_day: date, *, max_pages: int, source: str = "poll") -> dict[str, Any]:
    """Walk /executions back to `since_day` and write rollups plus coverage for the fully covered days."""
    today = datetime.now(timezone.utc).date()
    agg: dict[tuple, dict[str, int]] = {}
    names: dict[str, str] = {}
    oldest: Optional[date] = None
    seen_per_day: dict[date, int] = defaultdict(int)
    cursor = ""
    pages = 0
    reached = False
    while pages < max_pages:
        params: dict[str, Any] = {"limit": 250}
        if cursor:
            params["cursor"] = cursor
        status, body = await n8n_client.api_request(inst, "GET", "/api/v1/executions", params=params)
        if status != 200 or not isinstance(body, dict):
            return {"ok": False, "error": f"HTTP {status}", "pages": pages}
        pages += 1
        items = body.get("data") or []
        for e in items:
            started = _parse_iso(e.get("startedAt") or e.get("createdAt") or "")
            if started is None:
                continue
            d = started.astimezone(timezone.utc).date()
            oldest = d if oldest is None or d < oldest else oldest
            if d < since_day:
                reached = True
                continue
            seen_per_day[d] += 1
            bucket = bucket_for_mode(e.get("mode"))
            st = e.get("status")
            if bucket == "excluded" or st not in ("success", "error", "crashed"):
                continue
            wf = str(e.get("workflowId") or "")
            if not wf:
                continue
            wd = (e.get("workflowData") or {}).get("name")
            if wd:
                names[wf] = wd
            a = agg.setdefault((wf, d), defaultdict(int))
            ok = st == "success"
            if bucket == "production":
                a["runs"] += 1
                a["successes" if ok else "failures"] += 1
            else:
                a["sub_runs"] += 1
                a["sub_successes" if ok else "sub_failures"] += 1
        cursor = body.get("nextCursor") or ""
        if reached or not cursor or not items:
            break
    # Days fully inside the walk: from since_day when the walk reached it, else after the oldest seen day.
    first_covered = since_day if reached or not cursor else (oldest + timedelta(days=1) if oldest else today)
    covered: list[dict] = []
    d = first_covered
    while d <= today:
        counted = sum(v.get("runs", 0) for (wf, day), v in agg.items() if day == d)
        covered.append({"instance_id": inst["id"], "utc_day": d, "events_received": seen_per_day.get(d, 0),
                        "counted_runs": counted, "source": source})
        d += timedelta(days=1)
    rollups = [
        {"instance_id": inst["id"], "workflow_id": wf, "utc_day": day, "workflow_name": names.get(wf, ""), **v}
        for (wf, day), v in agg.items() if day >= first_covered
    ]
    await store.upsert_rollups(rollups)
    await store.upsert_coverage(covered)
    return {"ok": True, "pages": pages, "rollups": len(rollups), "covered_days": len(covered),
            "capped": not reached and bool(cursor)}


async def workflow_index(inst: dict, max_pages: int = 40) -> Optional[dict[str, dict]]:
    """{workflow_id: {name, active}} from /workflows, or None when the instance cannot be read."""
    out: dict[str, dict] = {}
    cursor = ""
    for _ in range(max_pages):
        params: dict[str, Any] = {"limit": 250}
        if cursor:
            params["cursor"] = cursor
        status, body = await n8n_client.api_request(inst, "GET", "/api/v1/workflows", params=params)
        if status != 200 or not isinstance(body, dict):
            return None
        for w in body.get("data") or []:
            out[str(w.get("id"))] = {"name": w.get("name") or "", "active": bool(w.get("active"))}
        cursor = body.get("nextCursor") or ""
        if not cursor:
            break
    return out
