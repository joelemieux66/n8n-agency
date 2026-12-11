"""Consumption meter: successful executions against a plan allowance.

The meter is one direct summary per instance per refresh, stored as a snapshot,
never reconstructed from buckets. The trend is separate: delta buckets per
refresh. A failed refresh keeps the last good snapshot flagged stale.
"""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timezone
from typing import Any, Optional

from backend import n8n_capabilities
from backend.config import get_instance_by_id, get_instances, instance_ids_in
from backend.database import get_db
from backend.jobs import LeaderLoop
from backend.modules.n8n_proxy import client as n8n_client

logger = logging.getLogger(__name__)

DAY = 86_400
BURN_WINDOW_DAYS = 30
DEFAULT_METER_WINDOW_DAYS = 90
BACKFILL_STEP_DAYS = 30
BACKFILL_MAX_BUCKETS = 12
REFRESH_SEC = 15 * 60
STALE_AFTER_SEC = 3 * REFRESH_SEC
LOCK_KEY = 0x434F4E53
# Community path: how far the /executions walk may go per refresh.
POLL_MAX_PAGES = 40

SCOPES = ("instance", "workspace", "fleet")


def _now() -> int:
    return int(time.time())


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


# ── allowances ───────────────────────────────────────────────────────────────


def _allowance_row(r) -> dict:
    return dict(r)


async def get_allowance(scope_type: str, scope_id: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.fetch(
        "SELECT * FROM consumption_allowances WHERE scope_type = ? AND scope_id = ?", (scope_type, scope_id)
    )
    return _allowance_row(rows[0]) if rows else None


async def list_allowances() -> list[dict]:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM consumption_allowances ORDER BY scope_type, scope_id")
    return [_allowance_row(r) for r in rows]


async def put_allowance(scope_type: str, scope_id: str, allowance: int, period_start: int, period_days: int,
                        baseline_successful: Optional[int], baseline_as_of: Optional[int], by: str) -> dict:
    db = await get_db()
    await db.execute(
        """INSERT INTO consumption_allowances
             (scope_type, scope_id, allowance_executions, period_start, period_days, baseline_successful,
              baseline_as_of, updated_by, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (scope_type, scope_id) DO UPDATE SET
             allowance_executions = EXCLUDED.allowance_executions, period_start = EXCLUDED.period_start,
             period_days = EXCLUDED.period_days, baseline_successful = EXCLUDED.baseline_successful,
             baseline_as_of = EXCLUDED.baseline_as_of, updated_by = EXCLUDED.updated_by,
             updated_at = EXCLUDED.updated_at""",
        (scope_type, scope_id, allowance, period_start, period_days, baseline_successful, baseline_as_of, by, _now()),
    )
    await db.commit()
    return await get_allowance(scope_type, scope_id)


async def delete_allowance(scope_type: str, scope_id: str) -> bool:
    db = await get_db()
    res = await db.execute(
        "DELETE FROM consumption_allowances WHERE scope_type = ? AND scope_id = ?", (scope_type, scope_id)
    )
    await db.commit()
    return bool(getattr(res, "rowcount", 0))


# ── snapshots and buckets ────────────────────────────────────────────────────


async def _store_snapshot(instance_id: str, status: str, successful: Optional[int], total: Optional[int],
                          failed: Optional[int], window_start: Optional[int], window_end: Optional[int],
                          message: str, path: str) -> None:
    """A non-reporting result never zeroes a prior reporting snapshot; it only flags it."""
    db = await get_db()
    now = _now()
    if status == "reporting":
        await db.execute(
            """INSERT INTO consumption_snapshots
                 (instance_id, reporting_status, successful, total, failed, window_start, window_end, message, path,
                  synced_at, good_at)
               VALUES (?, 'reporting', ?, ?, ?, ?, ?, '', ?, ?, ?)
               ON CONFLICT (instance_id) DO UPDATE SET
                 reporting_status = 'reporting', successful = EXCLUDED.successful, total = EXCLUDED.total,
                 failed = EXCLUDED.failed, window_start = EXCLUDED.window_start, window_end = EXCLUDED.window_end,
                 message = '', path = EXCLUDED.path, synced_at = EXCLUDED.synced_at, good_at = EXCLUDED.good_at""",
            (instance_id, successful, total, failed, window_start, window_end, path, now, now),
        )
    else:
        await db.execute(
            """INSERT INTO consumption_snapshots
                 (instance_id, reporting_status, successful, total, failed, window_start, window_end, message, path,
                  synced_at, good_at)
               VALUES (?, ?, NULL, NULL, NULL, NULL, NULL, ?, ?, ?, NULL)
               ON CONFLICT (instance_id) DO UPDATE SET
                 reporting_status = CASE WHEN consumption_snapshots.good_at IS NOT NULL THEN 'stale'
                                         ELSE EXCLUDED.reporting_status END,
                 message = EXCLUDED.message, path = EXCLUDED.path, synced_at = EXCLUDED.synced_at""",
            (instance_id, status, message[:300], path, now),
        )
    await db.commit()


async def list_snapshots(instance_ids: Optional[list[str]]) -> list[dict]:
    if instance_ids is not None and not instance_ids:
        return []
    db = await get_db()
    sql = "SELECT * FROM consumption_snapshots"
    params: list[Any] = []
    if instance_ids is not None:
        sql += " WHERE instance_id = ANY(?)"
        params.append(list(instance_ids))
    rows = [dict(r) for r in await db.fetch(sql, tuple(params))]
    now = _now()
    for r in rows:
        if r["reporting_status"] == "reporting" and now - int(r["synced_at"]) > STALE_AFTER_SEC:
            r["reporting_status"] = "stale"
    return rows


async def _upsert_bucket(instance_id: str, start: int, end: int, successful: int, total: int, failed: int) -> None:
    db = await get_db()
    await db.execute(
        """INSERT INTO consumption_buckets (instance_id, bucket_start, bucket_end, successful, total, failed)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (instance_id, bucket_start) DO UPDATE SET bucket_end = EXCLUDED.bucket_end,
             successful = EXCLUDED.successful, total = EXCLUDED.total, failed = EXCLUDED.failed""",
        (instance_id, start, end, successful, total, failed),
    )
    await db.commit()


async def _last_bucket_end(instance_id: str) -> Optional[int]:
    db = await get_db()
    rows = await db.fetch(
        "SELECT MAX(bucket_end) AS e FROM consumption_buckets WHERE instance_id = ?", (instance_id,)
    )
    return int(rows[0]["e"]) if rows and rows[0]["e"] is not None else None


async def _first_bucket_start(instance_id: str) -> Optional[int]:
    db = await get_db()
    rows = await db.fetch(
        "SELECT MIN(bucket_start) AS s FROM consumption_buckets WHERE instance_id = ?", (instance_id,)
    )
    return int(rows[0]["s"]) if rows and rows[0]["s"] is not None else None


async def list_buckets(instance_ids: Optional[list[str]], since: int) -> list[dict]:
    if instance_ids is not None and not instance_ids:
        return []
    db = await get_db()
    sql = "SELECT * FROM consumption_buckets WHERE bucket_end > ?"
    params: list[Any] = [since]
    if instance_ids is not None:
        sql += " AND instance_id = ANY(?)"
        params.append(list(instance_ids))
    sql += " ORDER BY bucket_start"
    return [dict(r) for r in await db.fetch(sql, tuple(params))]


# ── reading n8n ──────────────────────────────────────────────────────────────


async def read_insights_summary(inst: dict, start: int, end: int, timeout: float = n8n_client.TIMEOUT) -> dict:
    """n8n's own Insights summary for [start, end] (unix seconds), from `GET /api/v1/insights/summary`.

    kind `success` carries `total`, `failed`, `failure_rate` (0 to 1) and
    `average_run_time_ms`; the last two are None when n8n sent none. 403 is
    `key_missing_scope`, anything else `error`. Never raises.
    """
    status, body = await n8n_client.api_request(
        inst, "GET", "/api/v1/insights/summary", params={"startDate": _iso(start), "endDate": _iso(end)},
        timeout=timeout,
    )
    if status == 403:
        return {"kind": "key_missing_scope", "message": "The API key cannot read insights (HTTP 403)."}
    if status is None:
        return {"kind": "error", "message": "insights/summary did not answer."}
    if status != 200 or not isinstance(body, dict):
        return {"kind": "error", "message": f"insights/summary answered HTTP {status}."}
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    total = _num(data, "total")
    failed = _num(data, "failed")
    if total is None or failed is None:
        return {"kind": "error", "message": "insights/summary returned no total or failed count."}
    return {"kind": "success", "total": total, "failed": failed, "failure_rate": _float(data, "failureRate"),
            "average_run_time_ms": _float(data, "averageRunTime")}


async def _summary_licensed(inst: dict, start: int, end: int) -> dict:
    out = await read_insights_summary(inst, start, end)
    if out["kind"] != "success":
        return out
    total, failed = out["total"], out["failed"]
    return {"kind": "success", "successful": max(0, total - failed), "total": total, "failed": failed}


def _value(data: dict, key: str):
    v = data.get(key)
    return v.get("value") if isinstance(v, dict) else v


def _num(data: dict, key: str) -> Optional[int]:
    try:
        return int(_value(data, key))
    except (TypeError, ValueError):
        return None


def _float(data: dict, key: str) -> Optional[float]:
    v = _value(data, key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


async def _summary_community(inst: dict, start: int, end: int) -> dict:
    """Count from /executions. `capped` when the walk hit the page limit before `start`."""
    total = failed = 0
    cursor = ""
    reached = False
    for _ in range(POLL_MAX_PAGES):
        params: dict[str, Any] = {"limit": 250}
        if cursor:
            params["cursor"] = cursor
        status, body = await n8n_client.api_request(inst, "GET", "/api/v1/executions", params=params)
        if status == 401 or status == 403:
            return {"kind": "key_missing_scope", "message": f"The API key cannot read executions (HTTP {status})."}
        if status != 200 or not isinstance(body, dict):
            return {"kind": "error", "message": f"/executions answered HTTP {status}."}
        items = body.get("data") or []
        for e in items:
            ts = _parse(e.get("startedAt") or e.get("createdAt") or "")
            if ts is None:
                continue
            if ts < start:
                reached = True
                continue
            if ts > end:
                continue
            st = e.get("status")
            if st == "success":
                total += 1
            elif st in ("error", "crashed"):
                total += 1
                failed += 1
        cursor = body.get("nextCursor") or ""
        if reached or not cursor or not items:
            break
    return {"kind": "success", "successful": total - failed, "total": total, "failed": failed,
            "capped": not reached and bool(cursor)}


def _parse(s: str) -> Optional[int]:
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        return None


def _path_for(inst: dict) -> str:
    return "licensed" if n8n_capabilities.feature_available(inst, "insights") else "community"


async def _summary(inst: dict, start: int, end: int) -> tuple[dict, str]:
    path = _path_for(inst)
    if path == "licensed":
        out = await _summary_licensed(inst, start, end)
        if out["kind"] == "success":
            return out, path
        # A licensed instance whose insights refuse still has executions.
        path = "community"
    return await _summary_community(inst, start, end), path


def _anchor(allowance: Optional[dict], now: int) -> int:
    if allowance is None:
        return now - DEFAULT_METER_WINDOW_DAYS * DAY
    if allowance.get("baseline_successful") is not None and allowance.get("baseline_as_of") is not None:
        return int(allowance["baseline_as_of"])
    return int(allowance["period_start"])


async def _allowances_for_instance(inst: dict) -> list[dict]:
    """Every configured allowance covering this instance: its own, its workspace's and the fleet's."""
    out = []
    a = await get_allowance("instance", inst["id"])
    if a:
        out.append(a)
    ws = inst.get("workspace_id") or inst.get("workspace") or ""
    if ws:
        a = await get_allowance("workspace", ws)
        if a:
            out.append(a)
    a = await get_allowance("fleet", "all")
    if a:
        out.append(a)
    return out


def _anchors(allowances: list[dict], now: int) -> list[int]:
    """The start of every meter that counts this instance, earliest first (the default window when none)."""
    return sorted({_anchor(a, now) for a in allowances}) or [_anchor(None, now)]


async def _backfill(inst: dict, upper: int, anchors: list[int]) -> None:
    """Delta buckets from `upper` back to the earliest anchor, split at every anchor so each meter's start falls
    on a bucket edge and a later-starting scope sums whole buckets."""
    floor = anchors[0]
    end = upper
    for _ in range(BACKFILL_MAX_BUCKETS):
        if end <= floor:
            break
        start = max([floor, end - BACKFILL_STEP_DAYS * DAY, *[a for a in anchors if a < end]])
        delta, _ = await _summary(inst, start, end)
        if delta["kind"] != "success":
            break
        await _upsert_bucket(inst["id"], start, end, delta["successful"], delta["total"], delta["failed"])
        end = start


async def refresh_instance(inst: dict) -> dict:
    now = _now()
    # One snapshot per instance, counted from the earliest meter start that covers it; a scope that starts later
    # takes its share from the delta buckets (see `_scoped_snapshots`).
    anchors = _anchors(await _allowances_for_instance(inst), now)
    anchor = anchors[0]
    outcome, path = await _summary(inst, anchor, now)
    if outcome["kind"] == "success":
        status = "history_capped" if outcome.get("capped") else "reporting"
        await _store_snapshot(inst["id"], "reporting", outcome["successful"], outcome["total"], outcome["failed"],
                              anchor, now, "", path)
        if status == "history_capped":
            db = await get_db()
            await db.execute(
                "UPDATE consumption_snapshots SET reporting_status = 'history_capped' WHERE instance_id = ?",
                (inst["id"],),
            )
            await db.commit()
    else:
        await _store_snapshot(inst["id"], outcome["kind"], None, None, None, None, None,
                              outcome.get("message", ""), path)
        return {"instance_id": inst["id"], "status": outcome["kind"], "path": path}
    # Trend: backfill on first sight, and back to an earlier meter start added since; then append one delta
    # bucket since the last one.
    last_end = await _last_bucket_end(inst["id"])
    if last_end is None:
        await _backfill(inst, now, anchors)
    else:
        first_start = await _first_bucket_start(inst["id"])
        if first_start is not None and first_start > anchor:
            await _backfill(inst, first_start, anchors)
    if last_end is not None and now - last_end >= 60:
        delta, _ = await _summary(inst, last_end, now)
        if delta["kind"] == "success":
            await _upsert_bucket(inst["id"], last_end, now, delta["successful"], delta["total"], delta["failed"])
    return {"instance_id": inst["id"], "status": "reporting", "path": path,
            **{k: outcome[k] for k in ("successful", "total", "failed")}}


async def refresh_all() -> list[dict]:
    from backend import features
    if not features.enabled("consumption"):
        return []
    out = []
    for inst in get_instances():
        try:
            out.append(await refresh_instance(inst))
        except Exception as exc:
            logger.exception("consumption refresh failed for %s", inst.get("name") or inst.get("id"))
            await _store_snapshot(inst["id"], "error", None, None, None, None, None, str(exc), "")
            out.append({"instance_id": inst["id"], "status": "error"})
    return out


# ── the meter ────────────────────────────────────────────────────────────────


def compute(allowance: Optional[dict], snapshots: list[dict], buckets: list[dict], now: int) -> dict:
    """Manifest's computeConsumption: meter from snapshots, pace from the trend, both estimates."""
    reporting = [s for s in snapshots if s["reporting_status"] in ("reporting", "stale", "history_capped")]
    sum_ok = sum(int(s["successful"] or 0) for s in reporting)
    sum_total = sum(int(s["total"] or 0) for s in reporting)
    sum_failed = sum(int(s["failed"] or 0) for s in reporting)
    stale = any(s["reporting_status"] == "stale" for s in reporting)
    if allowance is None:
        return {"meter": {"used_successful": sum_ok if reporting else None, "total_activity": sum_total,
                          "failed": sum_failed, "stale": stale, "allowance": None}, "pace": None}
    baseline_applied = allowance.get("baseline_successful") is not None and allowance.get("baseline_as_of") is not None
    used = (int(allowance["baseline_successful"]) if baseline_applied else 0) + sum_ok
    total_allow = int(allowance["allowance_executions"])
    remaining = total_allow - used
    meter = {
        "used_successful": used if reporting else None,
        "remaining": remaining if reporting else None,
        "percent_used": (used / total_allow) if total_allow > 0 and reporting else None,
        "total_activity": sum_total,
        "failed": sum_failed,
        "failure_rate": (sum_failed / sum_total) if sum_total else 0.0,
        "baseline_applied": baseline_applied,
        "stale": stale,
        "allowance": total_allow,
    }
    period_start = int(allowance["period_start"])
    period_end = period_start + int(allowance["period_days"]) * DAY
    period = period_end - period_start
    percent_elapsed = (now - period_start) / period if period > 0 else 0.0
    anchor_x = int(allowance["baseline_as_of"]) if baseline_applied else period_start
    anchor_y = int(allowance["baseline_successful"]) if baseline_applied else 0
    bucket_total = sum(int(b["successful"]) for b in buckets if int(b["bucket_end"]) > anchor_x)
    reconcile = ((used - anchor_y) / bucket_total) if bucket_total > 0 else 0.0
    window_start = now - BURN_WINDOW_DAYS * DAY
    window_ok = sum(int(b["successful"]) for b in buckets if int(b["bucket_end"]) > window_start) * reconcile
    effective_days = max((now - max(period_start, window_start)) / DAY, 1.0)
    burn = window_ok / effective_days
    if not reporting:
        run_out = None
    elif remaining <= 0:
        run_out = now
    elif burn > 0:
        run_out = int(now + (remaining / burn) * DAY)
    else:
        run_out = None
    pace = {
        "period_start": period_start,
        "period_end": period_end,
        "percent_elapsed": percent_elapsed,
        "days_remaining": (period_end - now) / DAY,
        "burn_rate_per_day": burn,
        "burn_window_days": BURN_WINDOW_DAYS,
        "projected_run_out": run_out,
        "projected_run_out_vs_renewal_days": ((run_out - period_end) / DAY) if run_out is not None else None,
        "ideal_pace_per_day": total_allow / int(allowance["period_days"]) if int(allowance["period_days"]) > 0 else 0.0,
        "pace_delta": ((used / total_allow) - percent_elapsed) if total_allow > 0 else None,
    }
    return {"meter": meter, "pace": pace}


def _scope_instances(scope_type: str, scope_id: str, visible: Optional[list[str]]) -> Optional[list[str]]:
    if scope_type == "instance":
        ids = [scope_id]
    elif scope_type == "workspace":
        ids = instance_ids_in(scope_id)
    else:
        ids = None
    if visible is None:
        return ids
    if ids is None:
        return visible
    return [i for i in ids if i in visible]


def _bucket_sum(buckets: list[dict], start: int, end: int) -> dict:
    """Counts in [start, end] from one instance's delta buckets; a bucket that straddles an edge counts pro rata."""
    out = {"successful": 0.0, "total": 0.0, "failed": 0.0}
    for b in buckets:
        b0, b1 = int(b["bucket_start"]), int(b["bucket_end"])
        lo, hi = max(b0, start), min(b1, end)
        if hi <= lo or b1 <= b0:
            continue
        share = (hi - lo) / (b1 - b0)
        for f in out:
            out[f] += int(b[f] or 0) * share
    return {f: int(round(v)) for f, v in out.items()}


def _scoped_snapshots(snapshots: list[dict], buckets: list[dict], scope_anchor: int) -> list[dict]:
    """Each instance's counts from the scope's own start.

    A snapshot counts from the earliest meter start covering its instance. When the scope starts later, its share
    is the instance's delta buckets from the scope start; when the buckets do not reach back that far the
    snapshot stands and is marked `partial`.
    """
    by_instance: dict[str, list[dict]] = {}
    for b in buckets:
        by_instance.setdefault(b["instance_id"], []).append(b)
    out = []
    for snap in snapshots:
        s = dict(snap)
        start = s.get("window_start")
        if (s["reporting_status"] in ("reporting", "stale", "history_capped") and start is not None
                and int(start) != scope_anchor):
            own = by_instance.get(s["instance_id"], [])
            if own and min(int(b["bucket_start"]) for b in own) <= scope_anchor:
                s.update(_bucket_sum(own, scope_anchor, int(s.get("window_end") or _now())))
                s["window_start"] = scope_anchor
            else:
                s["partial"] = True
        out.append(s)
    return out


async def summary(scope_type: str, scope_id: str, visible: Optional[list[str]], fleet_allowance: bool = True) -> dict:
    """`fleet_allowance=False`: the caller is not in the install's org, so the install-wide fleet allowance is
    not theirs and their fleet meter has none."""
    ids = _scope_instances(scope_type, scope_id, visible)
    allowance = await get_allowance(scope_type, scope_id) if fleet_allowance or scope_type != "fleet" else None
    now = _now()
    buckets = await list_buckets(ids, now - 400 * DAY)
    snapshots = _scoped_snapshots(await list_snapshots(ids), buckets, _anchor(allowance, now))
    for s in snapshots:
        inst = get_instance_by_id(s["instance_id"]) or {}
        s["instance_name"] = inst.get("name") or s["instance_id"]
    result = compute(allowance, snapshots, buckets, now)
    return {"scope_type": scope_type, "scope_id": scope_id, "allowance": allowance, "instances": snapshots,
            "now": now, "estimate": True, **result}


async def trend(scope_type: str, scope_id: str, visible: Optional[list[str]], fleet_allowance: bool = True) -> dict:
    """`fleet_allowance=False`: the caller is not in the install's org, so the install-wide fleet allowance is
    not theirs and their fleet meter has none."""
    ids = _scope_instances(scope_type, scope_id, visible)
    allowance = await get_allowance(scope_type, scope_id) if fleet_allowance or scope_type != "fleet" else None
    now = _now()
    since = int(allowance["period_start"]) if allowance else now - DEFAULT_METER_WINDOW_DAYS * DAY
    buckets = await list_buckets(ids, since)
    by_end: dict[int, dict] = {}
    for b in buckets:
        k = int(b["bucket_end"])
        agg = by_end.setdefault(k, {"bucket_end": k, "successful": 0, "total": 0, "failed": 0})
        for f in ("successful", "total", "failed"):
            agg[f] += int(b[f])
    points = []
    cum = 0
    for k in sorted(by_end):
        cum += by_end[k]["successful"]
        points.append({**by_end[k], "cumulative_successful": cum})
    ideal = None
    if allowance:
        ideal = {"period_start": int(allowance["period_start"]),
                 "period_end": int(allowance["period_start"]) + int(allowance["period_days"]) * DAY,
                 "allowance": int(allowance["allowance_executions"])}
    return {"points": points, "ideal": ideal, "since": since}


loop = LeaderLoop("consumption-refresh", LOCK_KEY, REFRESH_SEC, refresh_all)


def start() -> None:
    loop.start()


async def stop() -> None:
    await loop.stop()
