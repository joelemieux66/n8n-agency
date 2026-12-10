"""Block Kit builders for the Slack surface. Section text caps at 3000 chars, so
everything user-supplied is truncated well under that."""

from __future__ import annotations

_STATUS_ICON = {
    "running": ":hourglass_flowing_sand:",
    "paused": ":pause_button:",
    "done": ":white_check_mark:",
    "error": ":x:",
}


def _trunc(s: str, n: int = 2800) -> str:
    s = s or ""
    return s if len(s) <= n else s[: n - 1] + "…"


def progress_blocks(agent_id: str, prompt: str, nodes: list[str], status: str) -> list[dict]:
    icon = _STATUS_ICON.get(status, ":robot_face:")
    timeline = " → ".join(nodes) if nodes else "starting…"
    return [
        {"type": "section", "text": {"type": "mrkdwn",
         "text": f"{icon} *{agent_id}* · _{status}_\n>{_trunc(prompt, 280)}"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"`{_trunc(timeline, 280)}`"}]},
    ]


def proposal_blocks(run_id: str, proposal_md: str) -> list[dict]:
    return [
        {"type": "section", "text": {"type": "mrkdwn",
         "text": ":warning: *Approval required*\n" + _trunc(proposal_md)}},
        {"type": "actions", "block_id": f"approve:{run_id}", "elements": [
            {"type": "button", "style": "primary", "action_id": "agent_approve",
             "text": {"type": "plain_text", "text": "Approve"}, "value": run_id,
             "confirm": {"title": {"type": "plain_text", "text": "Approve this change?"},
                         "text": {
                             "type": "mrkdwn",
                             "text": "It executes against live infrastructure after you confirm.",
                         },
                         "confirm": {"type": "plain_text", "text": "Approve"},
                         "deny": {"type": "plain_text", "text": "Cancel"}}},
            {"type": "button", "style": "danger", "action_id": "agent_reject",
             "text": {"type": "plain_text", "text": "Reject"}, "value": run_id},
        ]},
    ]


def result_blocks(agent_id: str, prompt: str, final_md: str, status: str, trace_url: str = "") -> list[dict]:
    icon = _STATUS_ICON.get(status, ":white_check_mark:")
    out = [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"{icon} *{agent_id}* · _{status}_"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": _trunc(final_md) or "_(no output)_"}},
    ]
    if trace_url:
        out.append({"type": "context", "elements": [
            {"type": "mrkdwn", "text": f":mag: <{trace_url}|View LangSmith trace>"}]})
    return out


def decision_context(who: str, action: str, note: str = "") -> list[dict]:
    verb = "approved" if action == "approve" else "rejected"
    tail = f" — {note}" if note else ""
    return [{"type": "context", "elements": [
        {"type": "mrkdwn", "text": f":bust_in_silhouette: *{who}* {verb} this change{tail}"}]}]
