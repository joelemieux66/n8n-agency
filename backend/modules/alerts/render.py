"""Rendering an alert transition for one channel. Pure: every fact comes in as an argument.

Every webhook key is always present; what cannot be built is null, never absent.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import quote

from backend.modules.alerts import constants as C

KIND_WORDS = {"failure": "failing", "finding": "changed behaviour", "coverage": "stopped reporting",
              "cost": "cost alert", "queue": "queue alert", "system": "alert"}
FINDING_LABELS = {"volume_drop": "Stopped running", "failure_rate_shift": "Failing more",
                  "volume_spike": "Running hot", "chronic_failures": "Keeps failing"}


def _iso(ts: Optional[int]) -> Optional[str]:
    return None if ts is None else datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat().replace("+00:00", "Z")


def title(alert: dict, transition: str) -> str:
    name = alert.get("workflow_name") or alert.get("workflow_id") or alert.get("instance_name") or "estate"
    kind = alert["kind"]
    ev = alert.get("evidence") or {}
    if kind == "failure":
        if transition == "opened":
            n = int(alert.get("failure_count") or 1)
            again = " again" if ev.get("again") else ""
            return f"{name} is failing{again}: {n} failure{'s' if n != 1 else ''}"
        if transition == "reminder":
            return f"{name} is still failing: {int(alert.get('failure_count') or 0)} failures"
        if transition == "recovered":
            return f"{name} recovered"
    if kind == "finding":
        label = FINDING_LABELS.get(ev.get("finding_kind") or ev.get("kind") or "", "Changed behaviour")
        if transition == "recovered":
            return f"{name}: {label} is no longer reported"
        return f"{name}: {label}"
    if transition == "recovered":
        return f"Resolved: {alert.get('title') or name}"
    return alert.get("title") or f"{name}: {KIND_WORDS.get(kind, 'alert')}"


def links(alert: dict, base_url: str) -> dict[str, Optional[str]]:
    base = (base_url or "").rstrip("/")
    wf = alert.get("workflow_id") or ""
    inst = alert.get("instance_id") or ""
    ev = alert.get("evidence") or {}
    return {
        "workflow": f"{base}/workflows/{quote(str(wf), safe='')}" if base and wf else None,
        "instance": f"{base}/#settings" if base and inst else None,
        "execution": (f"{base}/#errors?executionId={ev.get('execution_id')}"
                      if base and ev.get("execution_id") else None),
        "acknowledge": f"{base}/#reliability?alert={alert.get('id')}" if base and alert.get("id") else None,
        "n8n": (f"{ev['n8n_url'].rstrip('/')}/workflow/{wf}" if ev.get("n8n_url") and wf else None),
    }


def text(alert: dict, transition: str, base_url: str = "") -> str:
    """One paragraph for a chat channel."""
    ev = alert.get("evidence") or {}
    parts = [title(alert, transition)]
    if alert.get("instance_name"):
        parts.append(f"Instance: {alert['instance_name']}")
    if alert["kind"] == "failure" and transition != "recovered":
        if ev.get("node_name"):
            parts.append(f"Node: {ev['node_name']}")
        if ev.get("error_message"):
            parts.append(f"Error: {str(ev['error_message'])[:300]}")
    if alert["kind"] == "finding" and transition != "recovered":
        parts.append(f"Severity: {alert.get('severity')}")
        if ev.get("summary"):
            parts.append(ev["summary"])
    if alert.get("route_note"):
        parts.append(alert["route_note"])
    lk = links(alert, base_url)
    if lk["workflow"]:
        parts.append(lk["workflow"])
    return "\n".join(parts)


def slack_blocks(alert: dict, transition: str, base_url: str = "") -> list[dict]:
    lk = links(alert, base_url)
    colour = {"high": ":red_circle:", "medium": ":large_orange_circle:", "low": ":large_yellow_circle:"}
    emoji = (":white_check_mark:" if transition == "recovered"
             else colour.get(alert.get("severity", "high"), ":red_circle:"))
    body = text(alert, transition, "").split("\n", 1)
    blocks: list[dict] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"{emoji} *{body[0]}*"}},
    ]
    if len(body) > 1 and body[1].strip():
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": body[1][:2900]}})
    buttons = []
    if lk["workflow"]:
        buttons.append({"type": "button", "text": {"type": "plain_text", "text": "Open in n8n Agency"},
                        "url": lk["workflow"]})
    if lk["n8n"]:
        buttons.append({"type": "button", "text": {"type": "plain_text", "text": "Open in n8n"}, "url": lk["n8n"]})
    if buttons:
        blocks.append({"type": "actions", "elements": buttons})
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn",
                   "text": f"{alert['kind']} · {transition} · routed via {alert.get('route', '?')} · n8n Agency"}]})
    return blocks


def webhook_body(alert: dict, transition: str, notification_id: str, at: int, base_url: str = "") -> dict[str, Any]:
    ev = alert.get("evidence") or {}
    return {
        "id": notification_id,
        "type": f"alert.{transition}",
        "version": C.WEBHOOK_PAYLOAD_VERSION,
        "occurredAt": _iso(at),
        "title": title(alert, transition),
        "alert": {
            "id": alert.get("id"),
            "kind": alert["kind"],
            "severity": alert.get("severity"),
            "state": alert.get("state"),
            "transition": transition,
            "dedupKey": alert.get("dedup_key"),
            "openedAt": _iso(alert.get("opened_at")),
            "closedAt": _iso(alert.get("closed_at")),
            "closeReason": alert.get("close_reason"),
            "failureCount": alert.get("failure_count"),
            "workflow": {"id": alert.get("workflow_id") or None, "name": alert.get("workflow_name") or None},
            "instance": {"id": alert.get("instance_id") or None, "name": alert.get("instance_name") or None},
            "route": alert.get("route"),
            "evidence": ev,
        },
        "links": links(alert, base_url),
    }


def test_body(notification_id: str, at: int, destination_name: str) -> dict[str, Any]:
    return {
        "id": notification_id, "type": "test", "version": C.WEBHOOK_PAYLOAD_VERSION, "occurredAt": _iso(at),
        "title": f"Test from n8n Agency: alerts sent to {destination_name} arrive here",
        "alert": None,
        "links": {"workflow": None, "instance": None, "execution": None, "acknowledge": None, "n8n": None},
    }
