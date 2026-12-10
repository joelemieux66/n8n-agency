"""Storage for Claude Code agent runs."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from backend.database import get_db
from backend.websocket import manager

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def start_run(
    session_id: str,
    subagent_type: str = "",
    description: str = "",
    prompt: str = "",
    parent_run_id: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Record a new agent run. Called from PreToolUse hook on the Agent tool."""
    run_id = run_id or uuid.uuid4().hex
    started_at = _now_iso()
    db = await get_db()
    await db.execute(
        """INSERT INTO agent_runs
           (id, session_id, parent_run_id, subagent_type, description, prompt, status, started_at)
           VALUES (?, ?, ?, ?, ?, ?, 'running', ?)""",
        (run_id, session_id, parent_run_id, subagent_type, description, prompt, started_at),
    )
    await db.commit()

    payload = {
        "event": "agent.started",
        "id": run_id,
        "session_id": session_id,
        "parent_run_id": parent_run_id,
        "subagent_type": subagent_type,
        "description": description,
        "prompt": prompt[:400],  # truncate for broadcast
        "status": "running",
        "started_at": started_at,
    }
    await manager.broadcast("agent.started", payload)
    logger.info("Agent started: %s [%s] %s", run_id[:8], subagent_type, description[:60])
    return {"id": run_id, "started_at": started_at}


async def complete_run(
    run_id: str,
    result: str = "",
    error: str = "",
    token_usage: dict[str, Any] | None = None,
    status: str | None = None,
) -> dict[str, Any] | None:
    """Mark an agent run as completed/failed. Called from PostToolUse hook."""
    ended_at = _now_iso()
    status = status or ("failed" if error else "completed")
    usage_json = json.dumps(token_usage) if token_usage else ""

    db = await get_db()
    # Compute duration relative to started_at stored on the row.
    cursor = await db.execute(
        "SELECT started_at FROM agent_runs WHERE id = ?", (run_id,),
    )
    row = await cursor.fetchone()
    if not row:
        logger.warning("complete_run called for unknown run_id=%s", run_id)
        return None

    start_ts = datetime.strptime(row["started_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    end_ts = datetime.strptime(ended_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    duration_ms = int((end_ts - start_ts).total_seconds() * 1000)

    await db.execute(
        """UPDATE agent_runs
           SET status = ?, result = ?, error = ?, token_usage = ?,
               ended_at = ?, duration_ms = ?
           WHERE id = ?""",
        (status, result, error, usage_json, ended_at, duration_ms, run_id),
    )
    await db.commit()

    payload = {
        "event": "agent.completed",
        "id": run_id,
        "status": status,
        "result": result[:400],
        "error": error[:400],
        "duration_ms": duration_ms,
        "ended_at": ended_at,
    }
    await manager.broadcast("agent.completed", payload)
    logger.info("Agent %s: %s in %dms", status, run_id[:8], duration_ms)
    return {"id": run_id, "status": status, "duration_ms": duration_ms}


async def list_sessions(limit: int = 50) -> list[dict[str, Any]]:
    """Return recent Claude Code sessions that have agent activity."""
    db = await get_db()
    cursor = await db.execute(
        """SELECT
             session_id,
             COUNT(*) AS run_count,
             SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS running_count,
             SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_count,
             MIN(started_at) AS first_run_at,
             MAX(COALESCE(ended_at, started_at)) AS last_activity_at
           FROM agent_runs
           GROUP BY session_id
           ORDER BY last_activity_at DESC
           LIMIT ?""",
        (limit,),
    )
    rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def get_session_runs(session_id: str) -> list[dict[str, Any]]:
    """All runs for a single session, chronological."""
    db = await get_db()
    cursor = await db.execute(
        """SELECT * FROM agent_runs
           WHERE session_id = ?
           ORDER BY started_at ASC""",
        (session_id,),
    )
    rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def get_run(run_id: str) -> dict[str, Any] | None:
    db = await get_db()
    cursor = await db.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,))
    row = await cursor.fetchone()
    return dict(row) if row else None


async def get_live_runs() -> list[dict[str, Any]]:
    """All runs currently in status='running'."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT * FROM agent_runs WHERE status = 'running' ORDER BY started_at DESC",
    )
    rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def get_run_steps(parent_run_id: str) -> list[dict[str, Any]]:
    """Return all child step runs for a parent run, in chronological order."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT * FROM agent_runs WHERE parent_run_id = ? ORDER BY started_at ASC",
        (parent_run_id,),
    )
    rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def gc_stale_runs(stale_after_seconds: int = 3600) -> int:
    """Mark runs as 'stale' if they've been 'running' for too long.

    Claude Code hooks occasionally miss the PostToolUse event (process crash,
    hook timeout, etc.). Without this sweeper, runs would stay 'running'
    forever. We don't auto-delete — 'stale' is a terminal status the UI can
    show so the operator knows the row is likely abandoned.
    """
    db = await get_db()
    cursor = await db.execute(
        f"""UPDATE agent_runs
            SET status = 'stale',
                ended_at = agd_now(),
                duration_ms = CAST(
                  EXTRACT(EPOCH FROM (now() AT TIME ZONE 'UTC' - started_at::timestamp))
                  * 1000 AS BIGINT
                )
            WHERE status = 'running'
              AND started_at < agd_now('-{stale_after_seconds} seconds')""",
    )
    await db.commit()
    return cursor.rowcount
