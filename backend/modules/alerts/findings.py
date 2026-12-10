"""Reliability findings as alerts: a finding opening or clearing rides the scan's write."""

from __future__ import annotations

import time
from typing import Any

from backend.modules.alerts import delivery, store

LABELS = {"volume_drop": "Stopped running", "failure_rate_shift": "Failing more",
          "volume_spike": "Running hot", "chronic_failures": "Keeps failing"}


def dedup_key(instance_id: str, workflow_id: str, kind: str) -> str:
    return f"finding|{instance_id}|{workflow_id}|{kind}"


def _summary(kind: str, ev: dict[str, Any]) -> str:
    try:
        if kind == "volume_drop":
            d = ev["days"][0]
            return f"{d['runs']} runs against {d['expected']:.0f} expected"
        if kind == "failure_rate_shift":
            return f"{ev['rate'] * 100:.1f} % failing against {ev['baseline_rate'] * 100:.1f} % typical"
        if kind == "volume_spike":
            return f"{ev['day']['runs']} runs, {ev['multiple']:.1f}x the typical {ev['expected']:.0f}"
        if kind == "chronic_failures":
            return f"{ev['rate'] * 100:.1f} % of {ev['runs']} runs failed over 7 days"
    except (KeyError, TypeError, IndexError):
        pass
    return ""


async def finding_opened(finding_id: int, instance_id: str, workflow_id: str, workflow_name: str, kind: str,
                         severity: str, evidence: dict) -> None:
    at = int(time.time())
    ev = {"finding_kind": kind, "finding_id": finding_id, "summary": _summary(kind, evidence)}
    alert, opened = await store.open_or_touch(
        "finding", severity, dedup_key(instance_id, workflow_id, kind), instance_id, workflow_id, workflow_name,
        f"{workflow_name or workflow_id}: {LABELS.get(kind, kind)}", ev, at, finding_id=finding_id,
    )
    if opened:
        await delivery.announce(alert, "opened", at)
        await store.update_alert(alert["id"], last_notified_at=at)


async def finding_cleared(finding_id: int, instance_id: str, workflow_id: str, kind: str) -> None:
    at = int(time.time())
    alert = await store.open_by_key(dedup_key(instance_id, workflow_id, kind))
    if alert is None:
        return
    await store.close_alert(alert["id"], "normal", at)
    if alert.get("last_notified_at"):
        closed = {**alert, "state": "closed", "closed_at": at, "close_reason": "normal"}
        await delivery.announce(closed, "recovered", at)


async def raise_system(kind: str, severity: str, dedup_key_: str, title: str, detail: str = "",
                       instance_id: str = "", workflow_id: str = "") -> dict:
    """Generic entry for cost and system alerts: open on a transition, announce once."""
    at = int(time.time())
    alert, opened = await store.open_or_touch(kind, severity, dedup_key_, instance_id, workflow_id, "", title,
                                              {"detail": detail}, at)
    if opened:
        await delivery.announce(alert, "opened", at)
        await store.update_alert(alert["id"], last_notified_at=at)
    return alert


async def resolve_system(dedup_key_: str) -> bool:
    at = int(time.time())
    alert = await store.open_by_key(dedup_key_)
    if alert is None:
        return False
    await store.close_alert(alert["id"], "normal", at)
    if alert.get("last_notified_at"):
        closed = {**alert, "state": "closed", "closed_at": at, "close_reason": "normal"}
        await delivery.announce(closed, "recovered", at)
    return True
