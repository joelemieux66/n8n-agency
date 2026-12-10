"""Discord sink — channel-specific incoming webhooks."""

import logging
import os
from typing import Any

import httpx

logger = logging.getLogger(__name__)


def _webhook_url(channel: str) -> str | None:
    key = "AGENIUS_DISCORD_WEBHOOK_" + channel.replace("#", "").replace("-", "_").upper()
    return os.environ.get(key)


async def post(channel: str, text: str, embeds: list[dict] | None = None) -> dict[str, Any]:
    webhook = _webhook_url(channel)
    if not webhook:
        logger.info("[discord] stub (no webhook) channel=%s text=%s", channel, text[:200])
        return {"ok": False, "detail": "no-webhook-stub"}

    payload: dict[str, Any] = {"content": text[:2000]}
    if embeds:
        payload["embeds"] = embeds[:10]  # Discord limit
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(webhook, json=payload)
    return {"ok": r.status_code in (200, 204), "status": r.status_code, "detail": r.text[:200]}
