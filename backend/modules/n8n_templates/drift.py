"""Periodic sync check: re-reads every linked copy and stores its status.

Leader-elected, so several replicas check each copy once. The interval is
AGD_TEMPLATE_DRIFT_SEC (default 600 s); a manual Refresh in the view checks a
template's copies at once.
"""

from __future__ import annotations

import logging
import os

from backend.jobs import LeaderLoop

logger = logging.getLogger(__name__)

LOCK_KEY = 0x54504C44  # "TPLD"


def interval_sec() -> float:
    try:
        return max(60.0, float(os.environ.get("AGD_TEMPLATE_DRIFT_SEC", "600")))
    except ValueError:
        return 600.0


async def tick() -> None:
    from backend import features
    if not features.enabled("templates"):
        return
    from backend.modules.n8n_templates import service
    await service.recover_interrupted()
    try:
        n = await service.refresh_all()
        if n:
            logger.info("template drift check: %d linked copies checked", n)
    except Exception:  # noqa: BLE001
        logger.exception("template drift check failed")


loop = LeaderLoop("template-drift", LOCK_KEY, interval_sec(), tick)


def start() -> None:
    loop.start()


async def stop() -> None:
    await loop.stop()
