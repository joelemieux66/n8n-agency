"""Retention for pushed n8n events: prune at startup, then every few hours."""

import asyncio
import logging
import os
from typing import Optional

from backend.modules.n8n_events import store

logger = logging.getLogger(__name__)
INTERVAL_SECONDS = 6 * 3600
_task: Optional[asyncio.Task] = None


def retention_days() -> int:
    """AGD_N8N_EVENTS_RETENTION_DAYS, default 30; 0 keeps everything."""
    raw = os.environ.get("AGD_N8N_EVENTS_RETENTION_DAYS", "30").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        logger.warning("AGD_N8N_EVENTS_RETENTION_DAYS=%r is not an integer; using 30", raw)
        return 30


async def prune_once() -> int:
    days = retention_days()
    removed = await store.prune_events(days)
    if removed:
        logger.info("n8n_events retention: removed %d events older than %d days", removed, days)
    return removed


async def _loop() -> None:
    while True:
        try:
            await prune_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("n8n_events retention prune failed")
        await asyncio.sleep(INTERVAL_SECONDS)


def start() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_loop(), name="n8n_events_retention")


async def stop() -> None:
    global _task
    if _task is not None and not _task.done():
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
    _task = None
