"""Bridge between Slack and the langgraph_agent runner.

Reuses the runner/storage/registry unchanged: start a run, poll its record, and keep a
single in-place Slack message updated with the node timeline. On a HITL pause, post the
proposal + Approve/Reject buttons; on a button click, resume with the Slack user's
approver identity (the same decision-payload approver seam the HTTP resume route uses).

Polling (not WS subscription) is the v1 progress mechanism — robust and decoupled from
the dashboard broadcast manager; a run completes in seconds to a few minutes.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Optional

from . import approvers, blocks

logger = logging.getLogger(__name__)

# run_id -> {channel, ts, thread, agent, prompt}: the message we update in place.
_msg: dict[str, dict] = {}

_POLL_SECONDS = 4
_POLL_MAX = 180  # ~12 min ceiling per tracking pass


def _nodes(run: dict) -> list[str]:
    seen: list[str] = []
    for e in (run.get("events") or []):
        n = (e.get("node") or e.get("phase")) if isinstance(e, dict) else None
        if n and (not seen or seen[-1] != n):
            seen.append(n)
    return seen


async def invoke(agent_id: str, prompt: str, client, channel: str, thread_ts: Optional[str] = None) -> None:
    logger.info("agent_chat: invoke agent=%s channel=%s prompt=%r", agent_id, channel, prompt[:120])
    try:
        await _invoke(agent_id, prompt, client, channel, thread_ts)
    except Exception as e:  # noqa: BLE001 - surface to Slack instead of failing silently
        logger.exception("agent_chat: invoke failed: %s", e)
        try:
            await client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=f":x: agent error: {e}")
        except Exception:  # noqa: BLE001
            pass


async def _invoke(agent_id: str, prompt: str, client, channel: str, thread_ts: Optional[str] = None) -> None:
    from backend.modules.langgraph_agent import registry, runner, storage

    if runner.is_live():
        await client.chat_postMessage(channel=channel, thread_ts=thread_ts,
                                      text=":hourglass: A run is already in progress — try again in a moment.")
        return
    agent = registry.get_agent(agent_id)
    if agent is None:
        await client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=f":x: Unknown agent `{agent_id}`.")
        return

    model = (os.environ.get(agent.model_env, agent.default_model)
             if getattr(agent, "model_env", None) else agent.default_model)
    run = await storage.create_run(agent_id, prompt, prompt, model)
    rid = run["id"]
    posted = await client.chat_postMessage(channel=channel, thread_ts=thread_ts,
                                           text=f"Running {agent_id}",
                                           blocks=blocks.progress_blocks(agent_id, prompt, [], "running"))
    ts = posted["ts"]
    _msg[rid] = {"channel": channel, "ts": ts, "thread": thread_ts or ts, "agent": agent_id, "prompt": prompt}
    asyncio.create_task(runner.run(rid, agent_id, None, prompt))
    asyncio.create_task(_track(rid, client))


async def _track(run_id: str, client) -> None:
    """Poll the run record; update the in-place message; post buttons on pause; finalize on done."""
    from backend.modules.langgraph_agent import storage

    ctx = _msg.get(run_id) or {}
    ch, ts, agent, prompt = ctx.get("channel"), ctx.get("ts"), ctx.get("agent"), ctx.get("prompt")
    if not ch:
        return
    last = None
    posted_proposal = False
    # Poll through the WHOLE lifecycle, including a pause. The approval can come from
    # the Slack button OR the dashboard (or the HTTP route), so we keep polling until
    # the run finishes rather than returning at the pause — either way the Slack thread
    # gets the final result. ~66 min ceiling; the durable checkpointer is the real fix
    # for approvals that lag longer than that.
    for _ in range(1000):
        await asyncio.sleep(_POLL_SECONDS)
        run = await storage.get_run(run_id)
        if not run:
            continue
        st = run.get("status")
        nodes = _nodes(run)
        if st == "paused":
            if not posted_proposal:
                try:
                    await client.chat_postMessage(
                        channel=ch, thread_ts=ctx.get("thread"), text="Approval required",
                        blocks=blocks.proposal_blocks(run_id, run.get("triage_md") or "(no proposal)"))
                except Exception:  # noqa: BLE001
                    logger.exception("agent_chat: failed to post approval prompt")
                posted_proposal = True
            continue  # keep waiting for approval from whichever surface
        sig = (st, tuple(nodes))
        if sig != last:
            try:
                await client.chat_update(channel=ch, ts=ts, text=f"{agent}: {st}",
                                         blocks=blocks.progress_blocks(agent, prompt, nodes, st))
            except Exception:  # noqa: BLE001
                pass
            last = sig
        if st in ("done", "error"):
            trace = run.get("trace_url") or ""
            # The runner patches trace_url in shortly AFTER status flips to done
            # (LangSmith flush lag), so give it a few short polls to land before the
            # final render — we want the trace link in the returned message.
            if st == "done" and not trace:
                for _ in range(5):
                    await asyncio.sleep(2)
                    r2 = await storage.get_run(run_id)
                    if r2 and r2.get("trace_url"):
                        run, trace = r2, r2["trace_url"]
                        break
            try:
                await client.chat_update(channel=ch, ts=ts, text=f"{agent}: {st}",
                                         blocks=blocks.result_blocks(
                                             agent, prompt, run.get("triage_md") or "", st, trace
                                         ))
            except Exception:  # noqa: BLE001
                pass
            _msg.pop(run_id, None)
            return


async def decide(run_id: str, action: str, slack_user_id: str, username: str, email: str, client):
    """Resume a paused run. Returns (ok, error_message). Approve binds the Slack
    user's approver identity server-side (default-deny)."""
    from backend.modules.langgraph_agent import runner

    if not approvers.is_fleet_admin(slack_user_id):
        return False, "Installation Slack administrator required."
    if not runner.is_paused(run_id):
        return False, "this run is no longer awaiting approval."

    decision: dict = {"action": action}
    if action == "approve":
        ident = approvers.resolve(slack_user_id, email)
        if ident is None:
            return False, f"<@{slack_user_id}> is not authorized to approve."
        decision.update(ident)

    # The invoke()'s _track is still polling through the pause, so it will pick up the
    # resume -> done and post the final result. We only need to resume here.
    asyncio.create_task(runner.resume(run_id, decision))
    return True, None
