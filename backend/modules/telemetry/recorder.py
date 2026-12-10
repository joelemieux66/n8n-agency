"""Event recorder — fire-and-forget writes."""

from __future__ import annotations

import json
import logging
from typing import Any

from backend.config import load_config
from backend.database import get_db

logger = logging.getLogger(__name__)


async def _ensure_table() -> None:
    db = await get_db()
    await db.execute("""
        CREATE TABLE IF NOT EXISTS telemetry_events (
            id BIGSERIAL PRIMARY KEY,
            event TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}',
            occurred_at TEXT NOT NULL DEFAULT (agd_now())
        )
    """)
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_telemetry_event_occurred "
        "ON telemetry_events(event, occurred_at DESC)"
    )
    await db.commit()


def _enabled() -> bool:
    """Default on; `telemetry_enabled: false` in config.json turns it off. Rows stay in this database."""
    try:
        return load_config().get("telemetry_enabled", True)
    except Exception:
        return True


async def record(event: str, **payload: Any) -> None:
    """Record a single event. Never raises — telemetry failures must never
    block an API call. Payload fields are serialized as JSON; keep them
    small and scalar.

    Known events (spec: docs/specs/second-brain-integration-2026-04-18.md §6):
      - mcp_tool_call            {name}
      - note_write               {path, size}
      - note_read                {path}
      - note_search              {query_len, tag, results}
      - terminal_session_start   {ua?}
    """
    if not _enabled():
        return
    try:
        await _ensure_table()
        db = await get_db()
        await db.execute(
            "INSERT INTO telemetry_events (event, payload) VALUES (?, ?)",
            (event, json.dumps(payload, default=str)),
        )
        await db.commit()
    except Exception as e:
        # Log and swallow — telemetry is never load-bearing.
        logger.debug("telemetry: record(%r) failed: %s", event, e)
