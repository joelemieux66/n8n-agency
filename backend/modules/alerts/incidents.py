"""Failure incidents from the event stream, for workflows that opted in.

Open on the first failure and send nothing; announce `opened` after the group
wait with the count reached; remind every four hours; recover on a success
thirty minutes quiet; close silently after a week of silence.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from backend.modules.alerts import constants as C
from backend.modules.alerts import delivery, store

logger = logging.getLogger(__name__)


def dedup_key(instance_id: str, workflow_id: str) -> str:
    return f"failure|{instance_id}|{workflow_id}"


async def on_failure(instance_id: str, workflow_id: str, workflow_name: str, execution_id: str, node_name: str,
                     error_message: str, error_type: str, at: Optional[int] = None) -> Optional[dict]:
    """The flush's half: open or absorb. Sends nothing itself; the tick announces."""
    if not workflow_id or not await store.failure_alerts_enabled(instance_id, workflow_id):
        return None
    at = at or int(time.time())
    key = dedup_key(instance_id, workflow_id)
    again = await store.closed_exists(key)
    evidence = {"execution_id": execution_id, "node_name": node_name, "error_message": (error_message or "")[:500],
                "error_type": error_type, "again": again}
    alert, opened = await store.open_or_touch("failure", C.FAILURE_ALERT_SEVERITY, key, instance_id, workflow_id,
                                              workflow_name, f"{workflow_name or workflow_id} is failing", evidence, at,
                                              count_failure=True)
    if opened:
        return alert
    # A flush that absorbs a failure sends a reminder when the last message is old enough.
    last = alert.get("last_notified_at")
    if last and at - int(last) >= C.FAILURE_REPEAT_INTERVAL_SEC and not _quiet(alert, at):
        await delivery.announce(alert, "reminder", at)
        await store.update_alert(alert["id"], last_notified_at=at)
    return alert


async def on_success(instance_id: str, workflow_id: str, at: Optional[int] = None) -> None:
    """Record a counted success on the open incident; the tick decides recovery."""
    if not workflow_id:
        return
    alert = await store.open_by_key(dedup_key(instance_id, workflow_id))
    if alert is None:
        return
    at = at or int(time.time())
    if alert.get("last_success_at") is None or at > int(alert["last_success_at"]):
        await store.update_alert(alert["id"], last_success_at=at)


def _quiet(alert: dict, at: int) -> bool:
    """Acknowledged or snoozed: opened and reminders stay quiet, never a closure."""
    if alert.get("state") == "acknowledged":
        return True
    until = alert.get("snoozed_until")
    return bool(until and int(until) > at)


async def tick(at: Optional[int] = None) -> dict[str, int]:
    at = at or int(time.time())
    out = {"opened": 0, "recovered": 0, "closed": 0}
    for alert in await store.list_open("failure"):
        last_failure = int(alert["last_seen_at"])
        last_success = alert.get("last_success_at")
        enabled = await store.failure_alerts_enabled(alert["instance_id"], alert["workflow_id"])
        if not enabled:
            await store.close_alert(alert["id"], "disabled", at)
            out["closed"] += 1
            continue
        if at - last_failure >= C.FAILURE_AUTO_CLOSE_SEC:
            await store.close_alert(alert["id"], "auto_closed", at)
            out["closed"] += 1
            continue
        recovered = last_success is not None and int(last_success) > last_failure
        if recovered and at - last_failure >= C.FAILURE_CLOSE_AFTER_QUIET_SEC:
            await store.close_alert(alert["id"], "normal", at)
            if alert.get("last_notified_at"):
                closed = {**alert, "state": "closed", "closed_at": at, "close_reason": "normal"}
                await delivery.announce(closed, "recovered", at)
            out["closed"] += 1
            out["recovered"] += 1
            continue
        if alert.get("last_notified_at") is None and at - int(alert["opened_at"]) >= C.FAILURE_GROUP_WAIT_SEC \
                and not _quiet(alert, at):
            await delivery.announce(alert, "opened", at)
            await store.update_alert(alert["id"], last_notified_at=at)
            out["opened"] += 1
    return out


async def snooze(alert: dict, duration_sec: int, at: Optional[int] = None) -> int:
    at = at or int(time.time())
    until = at + int(duration_sec)
    await store.update_alert(alert["id"], snoozed_until=until)
    return until
