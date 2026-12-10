"""Message storage and WebSocket broadcast."""

import logging
from datetime import datetime, timezone
from typing import Any

from backend.database import get_db
from backend.websocket import manager

logger = logging.getLogger(__name__)

ALLOWED_LEVELS = {"info", "success", "warning", "error"}


async def store_message(message: dict[str, Any]) -> int:
    """Persist a message and broadcast it to connected clients. Returns the row id."""
    occurred_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    level = message.get("level", "info")
    if level not in ALLOWED_LEVELS:
        level = "info"

    org_id = message.get("org_id") or "default"
    db = await get_db()
    cursor = await db.execute(
        """INSERT INTO messages (title, body, level, source, occurred_at, org_id)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            message.get("title", ""),
            message.get("body", ""),
            level,
            message.get("source", ""),
            occurred_at,
            org_id,
        ),
    )
    await db.commit()
    message_id = cursor.lastrowid

    broadcast_data = {
        "id": message_id,
        "occurred_at": occurred_at,
        "title": message.get("title", ""),
        "body": message.get("body", ""),
        "level": level,
        "source": message.get("source", ""),
        "org_id": org_id,
    }
    await manager.broadcast("message", broadcast_data)
    logger.info(
        "Message [%s] %s: %s",
        level,
        message.get("source", ""),
        (message.get("title") or message.get("body") or "")[:80],
    )

    return message_id


def _org_clause(org_id: str) -> tuple[str, list]:
    """`org_id` narrows to one org's rows; "" is every row (edge mode, admin bearer)."""
    return (" AND org_id = ?", [org_id]) if org_id else ("", [])


async def get_messages(limit: int = 50, offset: int = 0, org_id: str = "") -> list[dict]:
    db = await get_db()
    clause, params = _org_clause(org_id)
    cursor = await db.execute(
        f"SELECT * FROM messages WHERE 1=1{clause} ORDER BY occurred_at DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    rows = await cursor.fetchall()
    return [dict(row) for row in rows]


async def clear_messages(before_date: str = "", org_id: str = "") -> int:
    db = await get_db()
    clause, params = _org_clause(org_id)
    if before_date:
        cursor = await db.execute(f"DELETE FROM messages WHERE occurred_at < ?{clause}", (before_date, *params))
    else:
        cursor = await db.execute(f"DELETE FROM messages WHERE 1=1{clause}", tuple(params))
    await db.commit()
    return cursor.rowcount


async def delete_message(message_id: int, org_id: str = "") -> bool:
    db = await get_db()
    clause, params = _org_clause(org_id)
    cursor = await db.execute(f"DELETE FROM messages WHERE id = ?{clause}", (message_id, *params))
    await db.commit()
    return cursor.rowcount > 0
