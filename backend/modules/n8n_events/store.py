"""Storage for pushed n8n events (table n8n_events, migration 008)."""

import json
from typing import Any, Optional

from backend.config import org_of_instance_id
from backend.database import get_db

COLUMNS = "id, instance_id, event_id, event_name, ts, received_at, workflow_id, execution_id, actor, payload_json"


def _row(r: Any) -> dict:
    d = dict(r)
    try:
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
    except ValueError:
        d["payload"] = {}
    return d


async def insert_events(instance_id: str, rows: list[dict], org_id: str = "") -> list[dict]:
    """Insert normalized events under the instance's org; returns the rows that were new (dedup on event_id)."""
    org = org_id or org_of_instance_id(instance_id)
    db = await get_db()
    inserted: list[dict] = []
    for r in rows:
        res = await db.execute(
            """INSERT INTO n8n_events
               (instance_id, org_id, event_id, event_name, ts, workflow_id, execution_id, actor, payload_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (instance_id, event_id) DO NOTHING""",
            (
                instance_id,
                org,
                r["event_id"],
                r["event_name"],
                r.get("ts") or "",
                r.get("workflow_id", ""),
                r.get("execution_id", ""),
                r.get("actor", ""),
                json.dumps(r.get("payload") or {}),
            ),
        )
        if getattr(res, "rowcount", 1):
            inserted.append(r)
    await db.commit()
    return inserted


async def list_events(
    instance_ids: Optional[list[str]],
    prefix: str = "",
    hours: int = 24,
    limit: int = 200,
    workflow_id: str = "",
) -> list[dict]:
    """Newest first. instance_ids None = fleet-wide; [] = nothing."""
    if instance_ids is not None and not instance_ids:
        return []
    sql = f"SELECT {COLUMNS} FROM n8n_events WHERE 1=1"
    params: list[Any] = []
    if instance_ids is not None:
        sql += " AND instance_id = ANY(?)"
        params.append(list(instance_ids))
    if prefix:
        sql += " AND event_name LIKE ?"
        params.append(prefix + "%")
    if hours and hours > 0:
        sql += " AND received_at >= agd_now(?)"
        params.append(f"-{int(hours)} hours")
    if workflow_id:
        sql += " AND workflow_id = ?"
        params.append(workflow_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 1000)))
    db = await get_db()
    res = await db.execute(sql, tuple(params))
    return [_row(r) for r in await res.fetchall()]


async def summary(instance_ids: Optional[list[str]] = None) -> dict[str, dict]:
    """Per-instance 24h counts and the last received event."""
    if instance_ids is not None and not instance_ids:
        return {}
    sql = """SELECT instance_id,
                    COUNT(*) FILTER (WHERE received_at >= agd_now('-24 hours')) AS count_24h,
                    COUNT(*) FILTER (WHERE event_name IN ('n8n.workflow.failed', 'n8n.workflow.crashed')
                                     AND received_at >= agd_now('-24 hours')) AS failed_24h,
                    MAX(received_at) AS last_event_at
             FROM n8n_events"""
    params: list[Any] = []
    if instance_ids is not None:
        sql += " WHERE instance_id = ANY(?)"
        params.append(list(instance_ids))
    sql += " GROUP BY instance_id"
    db = await get_db()
    res = await db.execute(sql, tuple(params))
    return {
        r["instance_id"]: {
            "count_24h": int(r["count_24h"] or 0),
            "failed_24h": int(r["failed_24h"] or 0),
            "last_event_at": r["last_event_at"],
        }
        for r in await res.fetchall()
    }


async def prune_events(days: int) -> int:
    """Delete events received more than `days` ago. Returns rows removed; 0 when disabled."""
    if days <= 0:
        return 0
    db = await get_db()
    res = await db.execute("DELETE FROM n8n_events WHERE received_at < agd_now(?)", (f"-{int(days)} days",))
    await db.commit()
    return int(getattr(res, "rowcount", 0) or 0)
