"""Event-class routing + coalescing + dispatch to sinks."""

import asyncio
import hashlib
import logging
import time
from typing import Any

from backend.database import get_db
from backend.modules.notifications.sinks import discord, slack

logger = logging.getLogger(__name__)

# Seeded without a channel: a route sends nothing until an operator names one.
DEFAULT_ROUTES = [
    # (event_class, slack_channel, discord_channel, severity, coalesce_seconds)
    ("errors.n8n_workflow", "", "", "warn",  60),
    ("errors.p0",           "", "", "error",  0),
    ("incident.escalation", "", "", "error",  0),
    ("backup.failure",      "", "", "error",  0),
]

# In-memory coalesce cache: {event_class+payload_hash: last_sent_ts}
_coalesce: dict[str, float] = {}


async def ensure_default_routes() -> None:
    db = await get_db()
    for ec, slack_ch, discord_ch, sev, coalesce in DEFAULT_ROUTES:
        await db.execute(
            """INSERT INTO notification_routes
               (event_class, slack_channel, discord_channel, severity, coalesce_seconds)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (event_class) DO NOTHING""",
            (ec, slack_ch, discord_ch, sev, coalesce),
        )
    await db.commit()


async def get_route(event_class: str) -> dict | None:
    db = await get_db()
    async with db.execute(
        "SELECT * FROM notification_routes WHERE event_class = ? AND enabled = 1",
        (event_class,),
    ) as cur:
        row = await cur.fetchone()
    return dict(row) if row else None


def _payload_hash(event_class: str, text: str) -> str:
    return hashlib.sha256(f"{event_class}|{text}".encode()).hexdigest()[:12]


def _should_coalesce(event_class: str, text: str, coalesce_seconds: int) -> bool:
    if coalesce_seconds <= 0:
        return False
    key = _payload_hash(event_class, text)
    last = _coalesce.get(key, 0.0)
    if time.time() - last < coalesce_seconds:
        return True
    _coalesce[key] = time.time()
    return False


async def send(
    event_class: str,
    text: str,
    blocks: list[dict] | None = None,
    embeds: list[dict] | None = None,
    thread_ts: str | None = None,
) -> dict[str, Any]:
    """Dispatch an event to its configured sinks. Returns per-sink result."""
    route = await get_route(event_class)
    if not route:
        return {"ok": False, "reason": "no-route", "event_class": event_class}

    if _should_coalesce(event_class, text, int(route.get("coalesce_seconds") or 0)):
        return {"ok": True, "coalesced": True, "event_class": event_class}

    tasks = {}
    if route.get("slack_channel"):
        tasks["slack"] = slack.post(route["slack_channel"], text, blocks=blocks, thread_ts=thread_ts)
    if route.get("discord_channel"):
        tasks["discord"] = discord.post(route["discord_channel"], text, embeds=embeds)

    if not tasks:
        return {"ok": False, "reason": "no-sinks"}

    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    out = {"ok": True, "event_class": event_class, "results": {}}
    for (name, _), res in zip(tasks.items(), results):
        if isinstance(res, Exception):
            out["results"][name] = {"ok": False, "error": str(res)}
            out["ok"] = False
        else:
            out["results"][name] = res
            if not res.get("ok"):
                out["ok"] = False
    return out
