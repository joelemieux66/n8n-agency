"""Telemetry routes — query counts and record terminal session starts."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from backend.database import get_db
from backend.modules.telemetry.recorder import _ensure_table, record

router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])


class SessionStartEvent(BaseModel):
    # Only field — if we need more context later, we can add user_agent etc.
    source: str = "terminal"


@router.post("/terminal/session")
async def record_terminal_session(req: SessionStartEvent):
    """Called by the Terminal view on mount so we can count session starts.
    Fire-and-forget from the client's perspective — no-op on a Free install."""
    await record("terminal_session_start", source=req.source)
    return {"ok": True}


@router.get("/admin")
async def counts(days: int = 7):
    """Event counts over the last N days. The maintainer's beta-period dashboard.
    Response: {event_name: count, ...}"""
    await _ensure_table()
    days = max(1, min(days, 365))
    db = await get_db()
    cur = await db.execute(
        "SELECT event, COUNT(*) as n FROM telemetry_events "
        "WHERE occurred_at > agd_now(?) "
        "GROUP BY event ORDER BY n DESC",
        (f"-{days} days",),
    )
    rows = await cur.fetchall()
    return {
        "window_days": days,
        "counts": {r["event"]: r["n"] for r in rows},
    }
