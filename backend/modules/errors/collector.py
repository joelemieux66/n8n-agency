"""Error storage and WebSocket broadcast."""

import asyncio
import logging
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from backend.config import get_active_instance_id, org_of_instance_id
from backend.database import get_db
from backend.websocket import manager

logger = logging.getLogger(__name__)

# Strong refs so fire-and-forget sink tasks are not collected mid-flight.
_sink_tasks: set[asyncio.Task] = set()


async def execution_id_exists(execution_id: str, instance_id: str = "") -> bool:
    """Return True if an error with this execution_id is already stored.

    Scoped by instance_id because different n8n instances use disjoint
    execution id spaces, so the same id string can legitimately appear on
    each. Pass instance_id="" to search across all instances (legacy behavior).
    """
    if not execution_id:
        return False
    db = await get_db()
    if instance_id:
        cursor = await db.execute(
            "SELECT 1 FROM errors WHERE execution_id = ? AND instance_id = ? LIMIT 1",
            (execution_id, instance_id),
        )
    else:
        cursor = await db.execute(
            "SELECT 1 FROM errors WHERE execution_id = ? LIMIT 1", (execution_id,)
        )
    return await cursor.fetchone() is not None


async def store_error(error: dict[str, Any]) -> int:
    """Store an error and broadcast to WebSocket clients. Returns the error ID.

    `error["instance_id"]` wins if the caller supplied it (e.g. webhook ingest
    that maps a known source instance). Otherwise we tag with the currently
    active instance so the UI can filter reliably, unless `error["org_id"]`
    names an org that does not own it (the active instance is global).
    """
    # A caller-supplied occurred_at (e.g. a backfilled execution's time) wins.
    occurred_at = str(error.get("occurred_at") or "") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    instance_id = error.get("instance_id") or ""
    org_id = error.get("org_id") or ""
    if not instance_id:
        active = get_active_instance_id() or ""
        if active and (not org_id or org_of_instance_id(active) == org_id):
            instance_id = active
    org_id = org_id or org_of_instance_id(instance_id)
    db = await get_db()
    cursor = await db.execute(
        """INSERT INTO errors
           (instance_id, org_id, workflow_id, workflow_name, execution_id,
            node_name, error_message, error_type, occurred_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            instance_id,
            org_id,
            error.get("workflow_id", "unknown"),
            error.get("workflow_name", "Unknown Workflow"),
            error.get("execution_id", ""),
            error.get("node_name", ""),
            error.get("error_message", "Unknown error"),
            error.get("error_type", "Error"),
            occurred_at,
        ),
    )
    await db.commit()
    error_id = cursor.lastrowid

    # Broadcast to connected clients. Include instance_id so the frontend can
    # decide whether the live event belongs to the current view.
    broadcast_data = {
        "id": error_id,
        "instance_id": instance_id,
        **error,
        "org_id": org_id,
        "occurred_at": occurred_at,
    }
    await manager.broadcast("error", broadcast_data)
    logger.info(
        "Error stored and broadcast: [%s/%s] %s",
        instance_id or "no-instance",
        error.get("workflow_name"),
        error.get("error_message", "")[:80],
    )

    # Ticket sink: fire-and-forget; no-ops when disabled and swallows its own failures.
    try:
        from backend.modules.ticket_sink.service import maybe_file_error

        task = asyncio.create_task(maybe_file_error(broadcast_data))
        _sink_tasks.add(task)
        task.add_done_callback(_sink_tasks.discard)
    except Exception:
        logger.debug("ticket sink dispatch failed", exc_info=True)

    return error_id


_RANGE_SQL = {
    "24h": "-1 day",
    "7d": "-7 days",
    "30d": "-30 days",
    "90d": "-90 days",
}


def _instance_clause(instance_id: "str | Sequence[str]", org_id: str = "") -> tuple[str, list]:
    """WHERE fragment for the instance filter, plus its parameters.

    A string scopes to one instance ("" means every instance). A sequence
    scopes to a set, and an EMPTY sequence matches nothing: a workspace with no
    instances shows no errors rather than all of them. With `org_id`, rows that
    name no instance but carry that org are included too (an org's `all` view).
    """
    if isinstance(instance_id, str):
        return ("instance_id = ?", [instance_id]) if instance_id else ("", [])
    ids = list(instance_id)
    if org_id:
        return "(instance_id = ANY(?) OR (instance_id = '' AND org_id = ?))", [ids, org_id]
    if not ids:
        return "FALSE", []
    return "instance_id = ANY(?)", [ids]


def _range_modifier(range_key: str) -> str | None:
    """Map a range key ('24h'/'7d'/'30d'/'90d') to an agd_now() interval. None ('all', empty) = no filter."""
    if not range_key:
        return None
    return _RANGE_SQL.get(range_key)


async def get_errors(
    limit: int = 50,
    offset: int = 0,
    workflow_id: str = "",
    range_key: str = "",
    instance_id: "str | Sequence[str]" = "",
    org_id: str = "",
) -> list[dict]:
    """Fetch recent errors, optionally bounded by a time range.

    Pass instance_id="" to list across all instances (legacy cross-instance
    view), a real id to scope to one instance, or a list of ids to scope to a
    workspace.
    """
    db = await get_db()
    modifier = _range_modifier(range_key)

    clauses = []
    params: list = []
    clause, clause_params = _instance_clause(instance_id, org_id)
    if clause:
        clauses.append(clause)
        params.extend(clause_params)
    if workflow_id:
        clauses.append("workflow_id = ?")
        params.append(workflow_id)
    if modifier:
        clauses.append(f"occurred_at >= agd_now('{modifier}')")

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM errors {where} ORDER BY occurred_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    cursor = await db.execute(sql, tuple(params))
    rows = await cursor.fetchall()
    return [dict(row) for row in rows]


async def get_error_count_24h(instance_id: "str | Sequence[str]" = "", org_id: str = "") -> int:
    """Count errors in the last 24 hours, optionally scoped to an instance or a set."""
    return await get_error_count_range("24h", instance_id, org_id=org_id)


async def get_error_count_range(range_key: str, instance_id: "str | Sequence[str]" = "", org_id: str = "") -> int:
    """Count errors within a named range ('all' or empty counts every stored error), optionally scoped."""
    modifier = _range_modifier(range_key)
    db = await get_db()
    clause, params = _instance_clause(instance_id, org_id)
    clauses = [c for c in (clause, f"occurred_at >= agd_now('{modifier}')" if modifier else "") if c]
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    cursor = await db.execute(f"SELECT COUNT(*) as cnt FROM errors{where}", tuple(params))
    row = await cursor.fetchone()
    return row["cnt"] if row else 0


async def get_errors_grouped(
    range_key: str = "",
    instance_id: "str | Sequence[str]" = "",
    limit: int = 100,
    org_id: str = "",
) -> list[dict]:
    """Aggregate errors by (workflow_id, node_name, error_type), optionally
    scoped to one instance and bounded by a time range.

    Returns one row per group with count, first/last occurrence, and the most
    recent execution_id + error_message as the representative sample. Ordered
    by last_occurred desc so the most recently failing groups float to the top.

    Uses window functions so we do the aggregation in a single query rather
    than N+1 correlated subqueries.
    """
    db = await get_db()
    modifier = _range_modifier(range_key)

    clauses: list[str] = []
    params: list = []
    clause, clause_params = _instance_clause(instance_id, org_id)
    if clause:
        clauses.append(clause)
        params.extend(clause_params)
    if modifier:
        clauses.append(f"occurred_at >= agd_now('{modifier}')")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    sql = f"""
        SELECT * FROM (
            SELECT
                instance_id,
                workflow_id,
                workflow_name,
                node_name,
                error_type,
                execution_id AS last_execution_id,
                error_message AS last_error_message,
                occurred_at AS last_occurred,
                COUNT(*)  OVER w AS count,
                MIN(occurred_at) OVER w AS first_occurred,
                ROW_NUMBER() OVER (
                    PARTITION BY instance_id, workflow_id, node_name, error_type
                    ORDER BY occurred_at DESC
                ) AS rn
            FROM errors
            {where}
            WINDOW w AS (PARTITION BY instance_id, workflow_id, node_name, error_type)
        )
        WHERE rn = 1
        ORDER BY last_occurred DESC
        LIMIT ?
    """
    params.append(limit)
    cursor = await db.execute(sql, tuple(params))
    rows = await cursor.fetchall()
    return [dict(row) for row in rows]


async def clear_errors(
    before_date: str = "",
    workflow_id: str = "",
    execution_id: str = "",
    instance_id: str | Sequence[str] = "",
    node_name: str = "",
    error_type: str = "",
    org_id: str = "",
) -> int:
    """Delete errors with any combination of filters: date, workflow_id,
    execution_id, instance_id, node_name, error_type.

    node_name + error_type + workflow_id is the grouping key the UI uses
    when collapsing duplicates, so "Clear This Group" translates to passing
    those three plus instance_id.
    """
    db = await get_db()
    clauses, params = [], []
    if before_date:
        clauses.append("occurred_at < ?")
        params.append(before_date)
    if workflow_id:
        clauses.append("workflow_id = ?")
        params.append(workflow_id)
    if execution_id:
        clauses.append("execution_id = ?")
        params.append(execution_id)
    clause, bound = _instance_clause(instance_id, org_id)
    if clause:
        clauses.append(clause)
        params.extend(bound)
    if node_name:
        clauses.append("node_name = ?")
        params.append(node_name)
    if error_type:
        clauses.append("error_type = ?")
        params.append(error_type)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cursor = await db.execute(f"DELETE FROM errors {where}", tuple(params))
    await db.commit()
    return cursor.rowcount
