"""Slack sink — Bot Token via slack_sdk if available, else webhook fallback."""

import logging
import os
from typing import Any

import httpx

logger = logging.getLogger(__name__)


def _bot_token() -> str | None:
    return os.environ.get("AGENIUS_SLACK_BOT_TOKEN") or os.environ.get("SLACK_BOT_TOKEN")


def _webhook_url(channel: str) -> str | None:
    # Per-channel override (env var pattern AGENIUS_SLACK_WEBHOOK_<CHANNEL>).
    key = "AGENIUS_SLACK_WEBHOOK_" + channel.replace("#", "").replace("-", "_").upper()
    specific = os.environ.get(key)
    if specific:
        return specific
    # INTERVIEW WIRING: ERROR_REPORT_WEBHOOK_SLACK is the catch-all for every channel,
    # so all events land in one Slack channel. Revert to per-channel afterward.
    return os.environ.get("ERROR_REPORT_WEBHOOK_SLACK") or os.environ.get("SLACK_WEBHOOK_URL")


async def post(
    channel: str, text: str, blocks: list[dict] | None = None, thread_ts: str | None = None
) -> dict[str, Any]:
    """Post a message. Returns {'ok': bool, 'ts': optional, 'channel': ..., 'detail': ...}."""
    token = _bot_token()
    if token:
        payload: dict[str, Any] = {"channel": channel, "text": text}
        if blocks:
            payload["blocks"] = blocks
        if thread_ts:
            payload["thread_ts"] = thread_ts
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                "https://slack.com/api/chat.postMessage",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
                json=payload,
            )
        data = r.json()
        return {"ok": bool(data.get("ok")), "ts": data.get("ts"), "channel": data.get("channel"), "detail": data}

    webhook = _webhook_url(channel)
    if not webhook:
        logger.info("[slack] stub (no token, no webhook) channel=%s text=%s", channel, text[:200])
        return {"ok": False, "detail": "no-credentials-stub"}

    payload = {"text": text}
    if blocks:
        payload["blocks"] = blocks
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(webhook, json=payload)
    return {"ok": r.status_code == 200, "detail": r.text[:200]}
