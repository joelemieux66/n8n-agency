"""Postgres storage for rollups, coverage, findings, dismissals and scans."""

from __future__ import annotations

import json
import time
from datetime import date
from typing import Any, Iterable, Optional

from backend.database import get_db
from backend.modules.reliability import constants as C
from backend.modules.reliability.series import DailyPoint, day_from_number, day_number


def now() -> int:
    return int(time.time())


# ── rollups and coverage ─────────────────────────────────────────────────────


async def upsert_rollups(rows: Iterable[dict]) -> int:
    """rows: instance_id, workflow_id, utc_day (date), runs, successes, failures, sub_*, workflow_name."""
    db = await get_db()
    n = 0
    for r in rows:
        await db.execute(
            """INSERT INTO reliability_daily_rollup
               (instance_id, workflow_id, utc_day, runs, successes, failures,
                sub_runs, sub_successes, sub_failures, workflow_name)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (instance_id, workflow_id, utc_day) DO UPDATE SET
                 runs = EXCLUDED.runs, successes = EXCLUDED.successes, failures = EXCLUDED.failures,
                 sub_runs = EXCLUDED.sub_runs, sub_successes = EXCLUDED.sub_successes,
                 sub_failures = EXCLUDED.sub_failures,
                 workflow_name = CASE WHEN EXCLUDED.workflow_name <> '' THEN EXCLUDED.workflow_name
                                      ELSE reliability_daily_rollup.workflow_name END""",
            (
                r["instance_id"], r["workflow_id"], r["utc_day"],
                int(r.get("runs", 0)), int(r.get("successes", 0)), int(r.get("failures", 0)),
                int(r.get("sub_runs", 0)), int(r.get("sub_successes", 0)), int(r.get("sub_failures", 0)),
                r.get("workflow_name") or "",
            ),
        )
        n += 1
    await db.commit()
    return n


async def upsert_coverage(rows: Iterable[dict]) -> int:
    db = await get_db()
    n = 0
    for r in rows:
        await db.execute(
            """INSERT INTO reliability_daily_coverage (instance_id, utc_day, events_received, counted_runs, source)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (instance_id, utc_day) DO UPDATE SET
                 events_received = GREATEST(reliability_daily_coverage.events_received, EXCLUDED.events_received),
                 counted_runs = GREATEST(reliability_daily_coverage.counted_runs, EXCLUDED.counted_runs),
                 source = CASE WHEN reliability_daily_coverage.source = 'backfill' THEN 'backfill'
                               ELSE EXCLUDED.source END""",
            (r["instance_id"], r["utc_day"], int(r.get("events_received", 0)), int(r.get("counted_runs", 0)),
             r.get("source") or "push"),
        )
        n += 1
    await db.commit()
    return n


async def coverage_days(instance_id: str) -> set[int]:
    db = await get_db()
    rows = await db.fetch("SELECT utc_day FROM reliability_daily_coverage WHERE instance_id = ?", (instance_id,))
    return {day_number(r["utc_day"]) for r in rows}


async def has_coverage(instance_id: str, source: Optional[str] = None) -> bool:
    db = await get_db()
    if source is None:
        row = await db.fetch("SELECT 1 FROM reliability_daily_coverage WHERE instance_id = ? LIMIT 1", (instance_id,))
    else:
        row = await db.fetch("SELECT 1 FROM reliability_daily_coverage WHERE instance_id = ? AND source = ? LIMIT 1",
                             (instance_id, source))
    return bool(row)


async def load_series(
    instance_id: str, first_day: int, last_day: int
) -> tuple[dict[str, list[DailyPoint]], dict[str, str]]:
    """Per-workflow daily points inside [first_day, last_day], plus the newest name per workflow."""
    db = await get_db()
    rows = await db.fetch(
        """SELECT workflow_id, utc_day, runs, failures, sub_runs, sub_failures, workflow_name
           FROM reliability_daily_rollup
           WHERE instance_id = ? AND utc_day BETWEEN ? AND ?
           ORDER BY workflow_id, utc_day""",
        (instance_id, day_from_number(first_day), day_from_number(last_day)),
    )
    series: dict[str, list[DailyPoint]] = {}
    names: dict[str, str] = {}
    for r in rows:
        series.setdefault(r["workflow_id"], []).append(
            DailyPoint(day_number(r["utc_day"]), r["runs"], r["failures"], r["sub_runs"], r["sub_failures"])
        )
        if r["workflow_name"]:
            names[r["workflow_id"]] = r["workflow_name"]
    return series, names


async def workflow_series(instance_id: str, workflow_id: str, days: int) -> list[dict]:
    db = await get_db()
    rows = await db.fetch(
        """SELECT r.utc_day, r.runs, r.successes, r.failures, r.sub_runs, r.sub_successes, r.sub_failures,
                  (c.instance_id IS NOT NULL) AS covered
           FROM reliability_daily_rollup r
           LEFT JOIN reliability_daily_coverage c ON c.instance_id = r.instance_id AND c.utc_day = r.utc_day
           WHERE r.instance_id = ? AND r.workflow_id = ? AND r.utc_day >= CURRENT_DATE - ?::int
           ORDER BY r.utc_day""",
        (instance_id, workflow_id, days),
    )
    return [{**dict(r), "utc_day": r["utc_day"].isoformat()} for r in rows]


async def estate_failures(instance_ids: Optional[list[str]], first_day: int, last_day: int) -> dict[str, int]:
    """Failures per instance (both buckets) in the window; the denominator of estate_share."""
    db = await get_db()
    sql = """SELECT instance_id, SUM(failures + sub_failures) AS f FROM reliability_daily_rollup
             WHERE utc_day BETWEEN ? AND ?"""
    params: list[Any] = [day_from_number(first_day), day_from_number(last_day)]
    if instance_ids is not None:
        sql += " AND instance_id = ANY(?)"
        params.append(list(instance_ids))
    sql += " GROUP BY instance_id"
    rows = await db.fetch(sql, tuple(params))
    return {r["instance_id"]: int(r["f"] or 0) for r in rows}


async def top_error_keys(instance_id: str, workflow_id: str, days: int, limit: int = 5) -> list[dict]:
    db = await get_db()
    rows = await db.fetch(
        """SELECT error_type, node_name, COUNT(*) AS n FROM errors
           WHERE instance_id = ? AND workflow_id = ? AND occurred_at >= agd_now(?)
           GROUP BY error_type, node_name ORDER BY n DESC LIMIT ?""",
        (instance_id, workflow_id, f"-{int(days)} days", limit),
    )
    return [{"error_type": r["error_type"], "node_name": r["node_name"], "count": int(r["n"])} for r in rows]


async def prune_rollups(days: int = C.ROLLUP_RETENTION_DAYS, batch: int = 5000) -> int:
    db = await get_db()
    res = await db.execute(
        """DELETE FROM reliability_daily_rollup WHERE (instance_id, workflow_id, utc_day) IN (
             SELECT instance_id, workflow_id, utc_day FROM reliability_daily_rollup
             WHERE utc_day < CURRENT_DATE - ?::int LIMIT ?)""",
        (days, batch),
    )
    await db.execute("DELETE FROM reliability_daily_coverage WHERE utc_day < CURRENT_DATE - ?::int", (days,))
    await db.commit()
    return int(getattr(res, "rowcount", 0) or 0)


# ── findings ─────────────────────────────────────────────────────────────────


def _finding_row(r) -> dict:
    d = dict(r)
    try:
        d["evidence"] = json.loads(d.pop("evidence_json") or "{}")
    except ValueError:
        d["evidence"] = None
    for k in ("window_start", "window_end"):
        if isinstance(d.get(k), date):
            d[k] = d[k].isoformat()
    d["label"] = C.LABELS.get(d["kind"], d["kind"])
    return d


async def all_finding_keys() -> dict[tuple[str, str, str], int]:
    db = await get_db()
    rows = await db.fetch("SELECT id, instance_id, workflow_id, kind FROM reliability_findings")
    return {(r["instance_id"], r["workflow_id"], r["kind"]): r["id"] for r in rows}


async def upsert_finding(instance_id: str, workflow_id: str, workflow_name: str, f, at: int) -> tuple[int, bool]:
    """Returns (id, opened): opened is True when this is a new episode."""
    db = await get_db()
    row = await db.fetch(
        """INSERT INTO reliability_findings
             (instance_id, workflow_id, workflow_name, kind, severity, score, magnitude, first_seen_at, last_seen_at,
              detector_version, window_start, window_end, evidence_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (instance_id, workflow_id, kind) DO UPDATE SET
             workflow_name = CASE WHEN EXCLUDED.workflow_name <> '' THEN EXCLUDED.workflow_name
                                  ELSE reliability_findings.workflow_name END,
             severity = EXCLUDED.severity, score = EXCLUDED.score, magnitude = EXCLUDED.magnitude,
             last_seen_at = EXCLUDED.last_seen_at, detector_version = EXCLUDED.detector_version,
             window_start = EXCLUDED.window_start, window_end = EXCLUDED.window_end,
             evidence_json = EXCLUDED.evidence_json
           RETURNING id, (xmax = 0) AS opened""",
        (instance_id, workflow_id, workflow_name or "", f.kind, f.severity, f.score, f.magnitude, at, at,
         C.DETECTOR_VERSION, day_from_number(f.window_start), day_from_number(f.window_end),
         json.dumps(f.evidence, default=str)),
    )
    await db.commit()
    return int(row[0]["id"]), bool(row[0]["opened"])


async def delete_findings(ids: list[int]) -> int:
    if not ids:
        return 0
    db = await get_db()
    res = await db.execute("DELETE FROM reliability_findings WHERE id = ANY(?)", (list(ids),))
    await db.commit()
    return int(getattr(res, "rowcount", 0) or 0)


async def get_finding(finding_id: int) -> Optional[dict]:
    db = await get_db()
    rows = await db.fetch("SELECT * FROM reliability_findings WHERE id = ?", (finding_id,))
    return _finding_row(rows[0]) if rows else None


async def list_findings(
    instance_ids: Optional[list[str]],
    kind: str = "",
    severity: str = "",
    workflow_id: str = "",
    tab: str = "changed",
    limit: int = 200,
) -> list[dict]:
    """tab: changed (three baseline kinds, not dismissed), chronic (keeps failing, not dismissed), dismissed, all."""
    if instance_ids is not None and not instance_ids:
        return []
    sql = """SELECT f.*, (d.instance_id IS NOT NULL) AS dismissed, d.reason AS dismiss_reason,
                    d.expires_at AS dismiss_expires_at
             FROM reliability_findings f
             LEFT JOIN reliability_dismissals d
               ON d.instance_id = f.instance_id AND d.workflow_id = f.workflow_id AND d.kind = f.kind
             WHERE 1=1"""
    params: list[Any] = []
    if instance_ids is not None:
        sql += " AND f.instance_id = ANY(?)"
        params.append(list(instance_ids))
    if kind:
        sql += " AND f.kind = ?"
        params.append(kind)
    if severity:
        sql += " AND f.severity = ?"
        params.append(severity)
    if workflow_id:
        sql += " AND f.workflow_id = ?"
        params.append(workflow_id)
    if tab == "changed":
        sql += " AND f.kind <> 'chronic_failures' AND d.instance_id IS NULL"
    elif tab == "chronic":
        sql += " AND f.kind = 'chronic_failures' AND d.instance_id IS NULL"
    elif tab == "dismissed":
        sql += " AND d.instance_id IS NOT NULL"
    sql += """ ORDER BY CASE f.severity WHEN 'high' THEN 3 WHEN 'medium' THEN 2 ELSE 1 END DESC, f.score DESC LIMIT ?"""
    params.append(max(1, min(int(limit), 1000)))
    db = await get_db()
    return [_finding_row(r) for r in await db.fetch(sql, tuple(params))]


async def summary(instance_ids: Optional[list[str]]) -> dict:
    if instance_ids is not None and not instance_ids:
        return {"open": {"high": 0, "medium": 0, "low": 0}, "dismissed": 0, "by_kind": {}}
    sql = """SELECT f.severity, f.kind, (d.instance_id IS NOT NULL) AS dismissed, COUNT(*) AS n
             FROM reliability_findings f
             LEFT JOIN reliability_dismissals d
               ON d.instance_id = f.instance_id AND d.workflow_id = f.workflow_id AND d.kind = f.kind"""
    params: list[Any] = []
    if instance_ids is not None:
        sql += " WHERE f.instance_id = ANY(?)"
        params.append(list(instance_ids))
    sql += " GROUP BY f.severity, f.kind, dismissed"
    db = await get_db()
    out = {"open": {"high": 0, "medium": 0, "low": 0}, "dismissed": 0, "by_kind": {k: 0 for k in C.KINDS}}
    for r in await db.fetch(sql, tuple(params)):
        if r["dismissed"]:
            out["dismissed"] += int(r["n"])
        else:
            out["open"][r["severity"]] = out["open"].get(r["severity"], 0) + int(r["n"])
            out["by_kind"][r["kind"]] = out["by_kind"].get(r["kind"], 0) + int(r["n"])
    return out


# ── dismissals ───────────────────────────────────────────────────────────────


async def get_dismissal(instance_id: str, workflow_id: str, kind: str) -> Optional[dict]:
    db = await get_db()
    rows = await db.fetch(
        "SELECT * FROM reliability_dismissals WHERE instance_id = ? AND workflow_id = ? AND kind = ?",
        (instance_id, workflow_id, kind),
    )
    return dict(rows[0]) if rows else None


async def put_dismissal(instance_id: str, workflow_id: str, kind: str, reason: str, expires_at: Optional[int],
                        severity: Optional[str], by: str) -> None:
    db = await get_db()
    await db.execute(
        """INSERT INTO reliability_dismissals
             (instance_id, workflow_id, kind, reason, expires_at, dismissed_severity, dismissed_by, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (instance_id, workflow_id, kind) DO UPDATE SET
             reason = EXCLUDED.reason, expires_at = EXCLUDED.expires_at,
             dismissed_severity = EXCLUDED.dismissed_severity, dismissed_by = EXCLUDED.dismissed_by,
             created_at = EXCLUDED.created_at""",
        (instance_id, workflow_id, kind, reason, expires_at, severity, by, now()),
    )
    await db.commit()


async def delete_dismissal(instance_id: str, workflow_id: str, kind: str) -> bool:
    db = await get_db()
    res = await db.execute(
        "DELETE FROM reliability_dismissals WHERE instance_id = ? AND workflow_id = ? AND kind = ?",
        (instance_id, workflow_id, kind),
    )
    await db.commit()
    return bool(getattr(res, "rowcount", 0))


async def sweep_dismissals(at: int) -> dict[str, int]:
    """Expired snoozes go; a snooze whose finding now stands at a higher severity goes too."""
    db = await get_db()
    expired = await db.execute(
        "DELETE FROM reliability_dismissals WHERE expires_at IS NOT NULL AND expires_at < ?", (at,)
    )
    outgrown = await db.execute(
        """DELETE FROM reliability_dismissals d USING reliability_findings f
           WHERE d.instance_id = f.instance_id AND d.workflow_id = f.workflow_id AND d.kind = f.kind
             AND d.expires_at IS NOT NULL
             AND (d.dismissed_severity IS NULL OR
                  CASE f.severity WHEN 'high' THEN 3 WHEN 'medium' THEN 2 ELSE 1 END >
                  CASE d.dismissed_severity WHEN 'high' THEN 3 WHEN 'medium' THEN 2 ELSE 1 END)"""
    )
    # Episode dismissals (no expiry) end with their finding.
    orphaned = await db.execute(
        """DELETE FROM reliability_dismissals d WHERE d.expires_at IS NULL AND NOT EXISTS (
             SELECT 1 FROM reliability_findings f
             WHERE f.instance_id = d.instance_id AND f.workflow_id = d.workflow_id AND f.kind = d.kind)"""
    )
    await db.commit()
    return {
        "expired": int(getattr(expired, "rowcount", 0) or 0),
        "outgrown": int(getattr(outgrown, "rowcount", 0) or 0),
        "orphaned": int(getattr(orphaned, "rowcount", 0) or 0),
    }


# ── scans ────────────────────────────────────────────────────────────────────


async def start_scan(trigger: str, at: int) -> int:
    db = await get_db()
    rows = await db.fetch(
        "INSERT INTO reliability_scans (started_at, status, trigger) VALUES (?, 'running', ?) RETURNING id",
        (at, trigger),
    )
    await db.commit()
    return int(rows[0]["id"])


async def finish_scan(scan_id: int, status: str, summary: dict, error: str = "") -> None:
    db = await get_db()
    await db.execute(
        "UPDATE reliability_scans SET finished_at = ?, status = ?, summary_json = ?, error_message = ? WHERE id = ?",
        (now(), status, json.dumps(summary, default=str), error[:500], scan_id),
    )
    await db.commit()


async def running_scan(max_age_sec: int = 1800) -> Optional[dict]:
    db = await get_db()
    rows = await db.fetch(
        "SELECT * FROM reliability_scans WHERE status = 'running' AND started_at > ? ORDER BY id DESC LIMIT 1",
        (now() - max_age_sec,),
    )
    return dict(rows[0]) if rows else None


async def last_terminal_scan() -> Optional[dict]:
    db = await get_db()
    rows = await db.fetch(
        "SELECT * FROM reliability_scans WHERE status <> 'running' ORDER BY id DESC LIMIT 1"
    )
    if not rows:
        return None
    d = dict(rows[0])
    try:
        d["summary"] = json.loads(d.pop("summary_json") or "{}")
    except ValueError:
        d["summary"] = {}
    return d
