"""The scan: the only thing that turns the pure detectors into stored rows.

Every instance is walked. Clearing is a set difference over the walk: an instance
whose n8n API cannot be read is listed under `unreachable` and its findings are kept,
never swept. A storage or programming error fails the whole scan. Instances with too
little covered history are held, not cleared.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import Any

import httpx

from backend.config import get_instances
from backend.jobs import LeaderLoop
from backend.modules.reliability import constants as C
from backend.modules.reliability import rollup, store
from backend.modules.reliability.detectors import DetectorInput, detect_all, judge_source_volume
from backend.modules.reliability.series import DailyPoint, day_from_number, today_utc_day

logger = logging.getLogger(__name__)

LOCK_KEY = 0x52454C49
TICK_SEC = 60.0
_local_lock = asyncio.Lock()


class InstanceUnreadable(RuntimeError):
    """The instance's n8n API could not be read this scan (a per-instance condition, not a scan failure)."""


class ScanConflict(Exception):
    def __init__(self, scan_id: int) -> None:
        super().__init__(f"scan {scan_id} is running")
        self.scan_id = scan_id


async def _refresh_history(inst: dict, today: int, summary: dict) -> None:
    """Rollups for this instance: events already landed; poll fills the rest."""
    is_push = (inst.get("event_source") or "poll") == "push"
    # Pushed events give coverage from the day streaming started; history before that comes from one backfill.
    if not await store.has_coverage(inst["id"], source="backfill"):
        since = day_from_number(today - C.BACKFILL_DAYS)
        res = await rollup.poll_instance(inst, since, max_pages=120, source="backfill")
        summary.setdefault("backfilled", []).append({inst["id"]: res})
        if not res.get("ok"):
            raise InstanceUnreadable(f"backfill of {inst.get('name') or inst['id']} failed: {res.get('error')}")
        return
    if not is_push:
        res = await rollup.poll_instance(inst, day_from_number(today - 2), max_pages=16, source="poll")
        summary.setdefault("polled", []).append({inst["id"]: res})
        if not res.get("ok"):
            raise InstanceUnreadable(f"poll of {inst.get('name') or inst['id']} failed: {res.get('error')}")


async def _notify(event: str, **fields: Any) -> None:
    """Best-effort hook into alert routing; a missing or failing module never fails the scan."""
    try:
        from backend.modules.alerts import findings as alert_findings
    except Exception:
        return
    try:
        await getattr(alert_findings, event)(**fields)
    except Exception:
        logger.exception("alert hook %s failed", event)


async def run_scan(trigger: str = "tick") -> dict[str, Any]:
    """One complete walk. Raises ScanConflict when one is already running."""
    running = await store.running_scan()
    if running:
        raise ScanConflict(int(running["id"]))
    if _local_lock.locked():
        raise ScanConflict(0)
    async with _local_lock:
        at = int(time.time())
        scan_id = await store.start_scan(trigger, at)
        summary: dict[str, Any] = {"scan_now": at, "instances": 0, "workflows": 0, "findings": 0,
                                   "opened": 0, "cleared": 0, "held": [], "coverage_warnings": [],
                                   "unreachable": []}
        try:
            await rollup.rebuild_from_events()
            today = today_utc_day()
            stale = await store.all_finding_keys()
            first_day = today - C.WINDOW_DAYS
            estate = await store.estate_failures(None, today - C.CHRONIC_WINDOW_DAYS, today - 1)
            for inst in get_instances():
                iid = inst["id"]
                try:
                    await _refresh_history(inst, today, summary)
                except (InstanceUnreadable, httpx.HTTPError) as exc:  # one unreadable instance never stops the fleet
                    # Not read this time: its findings stay as they are (never cleared by a partial walk).
                    summary["unreachable"].append({"instance_id": iid, "instance_name": inst.get("name") or iid,
                                                   "error": str(exc)[:300]})
                    for key in [k for k in stale if k[0] == iid]:
                        stale.pop(key)
                    continue
                coverage = await store.coverage_days(iid)
                covered_window = sum(1 for d in coverage if first_day <= d < today)
                held = {"instance_id": iid, "instance_name": inst.get("name") or iid, "covered_days": covered_window}
                if covered_window < C.CHRONIC_WINDOW_DAYS:
                    summary["held"].append({**held, "kinds": "all"})
                    for key in list(stale):
                        if key[0] == iid:
                            stale.pop(key)
                    continue
                hold_baseline = covered_window < C.MIN_COVERED_BASELINE_DAYS
                if hold_baseline:
                    summary["held"].append({**held, "kinds": "baseline"})
                series, names = await store.load_series(iid, first_day, today - 1)
                index = await rollup.workflow_index(inst)
                if index is None:
                    # Without the workflow list a deactivated workflow looks like a quiet one: volume_drop is not
                    # judged this time, so the open ones are kept rather than cleared by the sweep below.
                    for key in [k for k in stale if k[0] == iid and k[2] == "volume_drop"]:
                        stale.pop(key)
                summed: dict[int, DailyPoint] = {}
                for points in series.values():
                    for p in points:
                        s = summed.get(p.utc_day) or DailyPoint(p.utc_day)
                        summed[p.utc_day] = DailyPoint(p.utc_day, s.runs + p.runs, s.failures + p.failures)
                judgement = judge_source_volume(list(summed.values()), coverage, today)
                collapse = judgement.get("warning") if judgement["state"] == "collapsed" else None
                if collapse:
                    summary["coverage_warnings"].append({"instance_id": iid, **collapse})
                summary["instances"] += 1
                for wf_id, points in series.items():
                    summary["workflows"] += 1
                    meta = (index or {}).get(wf_id) or {}
                    name = meta.get("name") or names.get(wf_id, "")
                    inp = DetectorInput(points=points, coverage=coverage, active=meta.get("active", True), today=today)
                    found = detect_all(inp, collapse)
                    for f in found:
                        if f.kind == "volume_drop" and index is None:
                            continue  # cannot tell a deactivated workflow from a quiet one
                        if hold_baseline and f.kind != "chronic_failures":
                            continue
                        if f.kind in ("failure_rate_shift", "chronic_failures"):
                            f.evidence["top_error_keys"] = await store.top_error_keys(iid, wf_id, C.CHRONIC_WINDOW_DAYS)
                        if f.kind == "chronic_failures":
                            total = estate.get(iid) or 0
                            f.evidence["estate_share"] = (f.evidence["failures"] / total) if total else None
                        fid, opened = await store.upsert_finding(iid, wf_id, name, f, at)
                        summary["findings"] += 1
                        if opened:
                            summary["opened"] += 1
                            await _notify("finding_opened", finding_id=fid, instance_id=iid, workflow_id=wf_id,
                                          workflow_name=name, kind=f.kind, severity=f.severity, evidence=f.evidence)
                        stale.pop((iid, wf_id, f.kind), None)
                    if hold_baseline:
                        for key in [k for k in stale if k[0] == iid and k[1] == wf_id and k[2] != "chronic_failures"]:
                            stale.pop(key)
            # Whatever is left was not reached or no longer fires: cleared.
            for key, fid in stale.items():
                await _notify("finding_cleared", finding_id=fid, instance_id=key[0], workflow_id=key[1], kind=key[2])
            summary["cleared"] = await store.delete_findings(list(stale.values()))
            summary["dismissals"] = await store.sweep_dismissals(at)
            summary["pruned"] = await store.prune_rollups()
            await store.finish_scan(scan_id, "succeeded", summary)
            return {"id": scan_id, "status": "succeeded", **summary}
        except Exception as exc:
            logger.exception("reliability scan failed")
            await store.finish_scan(scan_id, "failed", summary, str(exc))
            return {"id": scan_id, "status": "failed", "error": str(exc), **summary}


async def maybe_scan() -> None:
    """Leader tick: scan when the last terminal run is older than the interval."""
    from backend import features
    if not features.enabled("reliability"):
        return
    if await store.running_scan():
        return
    last = await store.last_terminal_scan()
    if last and (int(time.time()) - int(last.get("finished_at") or last["started_at"])) < C.SCAN_MIN_INTERVAL_SEC:
        return
    try:
        await run_scan("tick")
    except ScanConflict:
        pass


loop = LeaderLoop("reliability-scan", LOCK_KEY, TICK_SEC, maybe_scan)


def start() -> None:
    loop.start()


async def stop() -> None:
    await loop.stop()


def yesterday_iso() -> str:
    return (day_from_number(today_utc_day()) - timedelta(days=1)).isoformat()
