"""The Slack Bolt app (Socket Mode) + its startup hook.

slack_bolt is imported lazily inside start_slack() so this module stays importable at
app boot even if the dependency or the tokens are absent. start_slack() is called from
main.py's lifespan and no-ops cleanly when Slack is not configured.
"""

from __future__ import annotations

import asyncio
import logging
import os

logger = logging.getLogger(__name__)

_handler = None  # the running AsyncSocketModeHandler (kept alive for the process)
_bolt = None  # the running AsyncApp; exposed so the HTTP investigate route can post


def get_client():
    """The fleet bot's Slack web client, or None when Slack is not running.

    The HTTP investigate route (http.py) uses this to post an auto-fired
    investigation into the IT channel as the FLEET BOT, so the same thread can
    carry the triage + Approve/Reject buttons (an incoming webhook cannot)."""
    return _bolt.client if _bolt is not None else None


def _tok(*names: str) -> str:
    for n in names:
        v = os.environ.get(n)
        if v:
            return v
    return ""


def slack_enabled() -> bool:
    return bool(_tok("SLACK_BOT_TOKEN", "AGENIUS_SLACK_BOT_TOKEN")
                and _tok("SLACK_APP_TOKEN", "AGENIUS_SLACK_APP_TOKEN"))


def default_agent() -> str:
    """The agent a bare @-mention, a DM or the investigate route runs."""
    from backend.modules.langgraph_agent import registry

    return os.environ.get("AGENT_CHAT_DEFAULT_AGENT", "").strip() or registry.DEFAULT_AGENT_ID


def _register(bolt) -> None:
    import re

    from . import approvers, runs

    @bolt.event("app_mention")
    async def _on_mention(event, client):
        if not approvers.is_fleet_admin(event.get("user")):
            return
        text = re.sub(r"<@[^>]+>", "", event.get("text", "")).strip()
        ch = event["channel"]
        thread = event.get("thread_ts") or event.get("ts")
        if not text:
            await client.chat_postMessage(channel=ch, thread_ts=thread,
                                          text="Ask me about your n8n fleet, for example _why did the last run fail?_")
            return
        await runs.invoke(default_agent(), text, client, ch, thread_ts=thread)

    @bolt.event("message")
    async def _on_dm(event, client):
        if not approvers.is_fleet_admin(event.get("user")):
            return
        # Only direct messages to the bot; ignore the bot's own posts, edits, joins, etc.
        if event.get("channel_type") != "im" or event.get("bot_id") or event.get("subtype"):
            return
        text = (event.get("text") or "").strip()
        if not text:
            return
        ch = event["channel"]
        await runs.invoke(default_agent(), text, client, ch, thread_ts=event.get("thread_ts") or event.get("ts"))

    @bolt.command("/agent")
    async def _cmd_agent(ack, command, client):
        await ack()
        if not approvers.is_fleet_admin(command.get("user_id")):
            return
        from backend.modules.langgraph_agent import registry
        text = (command.get("text") or "").strip()
        ch = command["channel_id"]
        parts = text.split(None, 1)
        if parts and registry.get_agent(parts[0]) is not None:
            agent_id, prompt = parts[0], (parts[1] if len(parts) > 1 else "")
        else:
            agent_id, prompt = registry.DEFAULT_AGENT_ID, text
        if not prompt:
            await client.chat_postMessage(channel=ch, text="Usage: `/agent [agent-id] <request>`")
            return
        await runs.invoke(agent_id, prompt, client, ch)

    @bolt.action("agent_approve")
    async def _approve(ack, body, client):
        await ack()
        await _decide(body, "approve", client)

    @bolt.action("agent_reject")
    async def _reject(ack, body, client):
        await ack()
        await _decide(body, "reject", client)


async def _decide(body, action: str, client) -> None:
    from . import blocks, runs

    run_id = body["actions"][0]["value"]
    user = body.get("user", {})
    uid = user.get("id", "")
    uname = user.get("username") or user.get("name") or uid
    ch = body["channel"]["id"]
    ts = body["message"]["ts"]

    ok, err = await runs.decide(run_id, action, uid, uname, "", client)
    if not ok:
        await client.chat_postMessage(channel=ch, thread_ts=ts, text=f":no_entry: {err}")
        return
    # Replace the buttons with a record of who decided (keep the proposal section).
    try:
        keep = body["message"]["blocks"][:1]
        await client.chat_update(channel=ch, ts=ts, text="decision recorded",
                                 blocks=keep + blocks.decision_context(uname, action))
    except Exception:  # noqa: BLE001
        pass


async def start_slack() -> None:
    """Start the Socket Mode handler as a background task. No-op when unconfigured."""
    global _handler
    if not slack_enabled():
        logger.info("agent_chat: Slack disabled (set SLACK_BOT_TOKEN + SLACK_APP_TOKEN to enable)")
        return
    try:
        from slack_bolt.adapter.socket_mode.aiohttp import AsyncSocketModeHandler
        from slack_bolt.async_app import AsyncApp
    except Exception as e:  # noqa: BLE001
        logger.warning("agent_chat: slack_bolt not installed (%s), Slack disabled. Install the 'slack' extra.", e)
        return

    global _bolt
    bolt = AsyncApp(token=_tok("SLACK_BOT_TOKEN", "AGENIUS_SLACK_BOT_TOKEN"), logger=logger)
    _bolt = bolt
    _register(bolt)
    _handler = AsyncSocketModeHandler(bolt, _tok("SLACK_APP_TOKEN", "AGENIUS_SLACK_APP_TOKEN"))
    asyncio.create_task(_handler.start_async())
    logger.info("agent_chat: Slack Socket Mode started (/agent)")
