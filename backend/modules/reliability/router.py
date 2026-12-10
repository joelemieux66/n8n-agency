"""Reliability API: the findings queue, dismissals, activity and the scan."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend import audit
from backend.auth_gate import require_trusted_request
from backend.config import get_instance_by_id
from backend.modules.reliability import constants as C
from backend.modules.reliability import scan, store
from backend.roles import require_role
from backend.workspaces import current_workspace, in_scope, scope_filter

router = APIRouter(prefix="/api/reliability", tags=["reliability"])
_READ = [Depends(require_trusted_request), Depends(require_role("viewer"))]
_WRITE = [Depends(require_trusted_request), Depends(require_role("operator"))]


class DismissRequest(BaseModel):
    reason: str = ""
    days: Optional[int] = None


def _snooze_expiry(days: int) -> int:
    """00:00 UTC of today plus `days`: the promise is a date, not a duration."""
    today = datetime.now(timezone.utc).date()
    target = datetime.combine(today + timedelta(days=days), datetime.min.time(), tzinfo=timezone.utc)
    return int(target.timestamp())


@router.get("/findings", dependencies=_READ)
async def list_findings(
    kind: str = "", severity: str = "", instance_id: str = "", workflow_id: str = "", tab: str = "changed",
    limit: int = 200, workspace: str = Depends(current_workspace),
):
    ids = scope_filter(workspace)
    if instance_id:
        if not in_scope(instance_id, workspace):
            raise HTTPException(status_code=404, detail="Instance not in workspace")
        ids = [instance_id]
    if kind and kind not in C.KINDS:
        raise HTTPException(status_code=400, detail=f"kind must be one of {', '.join(C.KINDS)}")
    rows = await store.list_findings(ids, kind=kind, severity=severity, workflow_id=workflow_id, tab=tab, limit=limit)
    for r in rows:
        inst = get_instance_by_id(r["instance_id"])
        r["instance_name"] = (inst or {}).get("name") or r["instance_id"]
    return {"findings": rows, "workspace": workspace, "labels": C.LABELS}


@router.get("/findings/{finding_id}", dependencies=_READ)
async def get_finding(finding_id: int, workspace: str = Depends(current_workspace)):
    f = await store.get_finding(finding_id)
    if not f or not in_scope(f["instance_id"], workspace):
        raise HTTPException(status_code=404, detail="Finding not found")
    f["dismissal"] = await store.get_dismissal(f["instance_id"], f["workflow_id"], f["kind"])
    return f


@router.post("/findings/{finding_id}/dismiss", dependencies=_WRITE)
async def dismiss(finding_id: int, body: DismissRequest, request: Request, workspace: str = Depends(current_workspace)):
    f = await store.get_finding(finding_id)
    if not f or not in_scope(f["instance_id"], workspace):
        raise HTTPException(status_code=404, detail="Not currently a finding")
    expires: Optional[int] = None
    severity: Optional[str] = None
    if f["kind"] == "chronic_failures":
        if body.reason not in C.SNOOZE_REASONS:
            raise HTTPException(status_code=400, detail=f"reason must be one of {', '.join(C.SNOOZE_REASONS)}")
        if body.days is None or not (C.SNOOZE_MIN_DAYS <= int(body.days) <= C.SNOOZE_MAX_DAYS):
            raise HTTPException(status_code=400, detail=f"days must be {C.SNOOZE_MIN_DAYS}..{C.SNOOZE_MAX_DAYS}")
        expires = _snooze_expiry(int(body.days))
        severity = f["severity"]
    elif body.days is not None:
        raise HTTPException(status_code=400, detail="Only Keeps failing findings take a snooze duration")
    by = audit.actor() or ""
    await store.put_dismissal(f["instance_id"], f["workflow_id"], f["kind"], body.reason, expires, severity, by)
    audit.record("reliability.dismiss", finding_id=finding_id, kind=f["kind"], instance_id=f["instance_id"],
                 workflow_id=f["workflow_id"], expires_at=expires)
    return {"ok": True, "expires_at": expires}


@router.delete("/findings/{finding_id}/dismiss", dependencies=_WRITE)
async def undismiss(finding_id: int, workspace: str = Depends(current_workspace)):
    f = await store.get_finding(finding_id)
    if not f or not in_scope(f["instance_id"], workspace):
        raise HTTPException(status_code=404, detail="Finding not found")
    removed = await store.delete_dismissal(f["instance_id"], f["workflow_id"], f["kind"])
    return {"ok": True, "removed": removed}


@router.get("/summary", dependencies=_READ)
async def summary(workspace: str = Depends(current_workspace)):
    ids = scope_filter(workspace)
    data = await store.summary(ids)
    last = await store.last_terminal_scan()
    if last and ids is not None:
        # The scan walks the whole fleet; a scoped caller sees only its own instances in the per-instance lists.
        visible = set(ids)
        s = last.get("summary") or {}
        for k in ("unreachable", "held", "coverage_warnings"):
            if isinstance(s.get(k), list):
                s[k] = [e for e in s[k] if not isinstance(e, dict) or e.get("instance_id") in visible]
    running = await store.running_scan()
    return {
        **data,
        "last_scan": last,
        "running": bool(running),
        "labels": C.LABELS,
        "thresholds": {
            "window_days": C.WINDOW_DAYS, "min_covered_baseline_days": C.MIN_COVERED_BASELINE_DAYS,
            "min_runs_per_day": C.MIN_RUNS_PER_DAY, "collapse_ratio": C.COLLAPSE_RATIO,
            "chronic_window_days": C.CHRONIC_WINDOW_DAYS, "chronic_rate_min": C.CHRONIC_RATE_MIN,
        },
        "detector_version": C.DETECTOR_VERSION,
        "workspace": workspace,
    }


@router.get("/workflows/{instance_id}/{workflow_id}/activity", dependencies=_READ)
async def activity(instance_id: str, workflow_id: str, weeks: int = 4, workspace: str = Depends(current_workspace)):
    if not in_scope(instance_id, workspace):
        raise HTTPException(status_code=404, detail="Instance not in workspace")
    weeks = weeks if weeks in (2, 4, 8) else 4
    days = await store.workflow_series(instance_id, workflow_id, weeks * 7)
    covered = await store.coverage_days(instance_id)
    findings = await store.list_findings([instance_id], workflow_id=workflow_id, tab="all")
    return {"days": days, "covered_days": len(covered), "findings": findings, "weeks": weeks}


@router.post("/scan", dependencies=_WRITE)
async def rescan(wait: bool = True):
    if wait:
        try:
            result = await scan.run_scan("manual")
        except scan.ScanConflict as exc:
            raise HTTPException(status_code=409,
                                detail={"message": "A scan is already running", "scan_id": exc.scan_id})
        audit.record("reliability.scan", status=result.get("status"), findings=result.get("findings"))
        return result
    asyncio.create_task(scan.run_scan("manual"))
    return {"started": True}
