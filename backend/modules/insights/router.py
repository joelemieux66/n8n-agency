"""Insights API — execution analytics endpoints.

Single endpoint pattern: GET /api/insights with `range` and `instance_id`
query params. Returns the full payload in one round-trip so the frontend
doesn't have to chain four fetches.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from backend import audit
from backend.auth_gate import require_trusted_request
from backend.config import get_instance_by_id
from backend.modules.errors.router import _scope_instance, _unattributed_org
from backend.modules.insights import consumption
from backend.modules.insights.aggregator import get_insights, invalidate_org
from backend.roles import install_role, require_role
from backend.workspaces import current_org, current_workspace, in_scope, scope_filter, workspace_visible

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/insights", tags=["insights"])


@router.get("", dependencies=[Depends(require_trusted_request), Depends(require_role("viewer"))])
async def get_insights_payload(
    range: str = Query("24h", pattern="^(24h|7d|30d)$"),
    instance_id: str = Query("active"),
    workspace: str = Depends(current_workspace),
):
    """Full insights payload for one range and one scope.

    The scope is the errors router's: `active` is the caller's active instance, `all` is the instances of
    the caller's workspace or org, an id outside the caller's scope is a 404. Executions are read from the
    instances in scope.
    """
    scope = _scope_instance(instance_id, workspace)
    return await get_insights(scope, range_key=range, org_id=_unattributed_org(workspace, scope))


@router.post("/refresh", dependencies=[Depends(require_trusted_request), Depends(require_role("viewer"))])
async def refresh_insights(instance_id: str = Query(""), range: str = Query(""),
                           workspace: str = Depends(current_workspace)):
    """Drop the caller's org's cached payloads so the next GET re-fetches from n8n. Used by Refresh button."""
    if instance_id:
        _scope_instance(instance_id, workspace)
    n = invalidate_org(current_org() or "", range if range in ("24h", "7d", "30d") else "")
    return {"dropped": n, "ok": True}


# ── Consumption meter ────────────────────────────────────────────────────────

_READ = [Depends(require_trusted_request), Depends(require_role("viewer"))]
_WRITE = [Depends(require_trusted_request), Depends(require_role("operator"))]


class AllowanceBody(BaseModel):
    allowance_executions: int
    period_start: int
    period_days: int
    baseline_successful: Optional[int] = None
    baseline_as_of: Optional[int] = None


def _fleet_is_yours(request: Request) -> bool:
    """The fleet allowance is one row for the install: only the install's own org reads or sets it.
    Edge mode has a single org."""
    from backend.auth import mode

    return mode.effective() == "edge" or bool(install_role(request))


def _check_scope(scope_type: str, scope_id: str, workspace: str) -> None:
    """The scope exists and is the caller's: another org's instance or workspace reads as unknown."""
    if scope_type not in consumption.SCOPES:
        raise HTTPException(status_code=400, detail="scope_type must be instance, workspace or fleet")
    if scope_type == "instance" and (not get_instance_by_id(scope_id) or not in_scope(scope_id, workspace)):
        raise HTTPException(status_code=404, detail="Unknown instance")
    if scope_type == "workspace" and not workspace_visible(scope_id):
        raise HTTPException(status_code=404, detail="Unknown workspace")
    if scope_type == "fleet" and scope_id != "all":
        raise HTTPException(status_code=400, detail="fleet scope_id is 'all'")


def _check_writable(request: Request, scope_type: str, scope_id: str, workspace: str) -> None:
    _check_scope(scope_type, scope_id, workspace)
    if scope_type == "fleet" and not _fleet_is_yours(request):
        raise HTTPException(status_code=403, detail="The fleet allowance belongs to the install's organization")


@router.get("/consumption/summary", dependencies=_READ)
async def consumption_summary(
    request: Request, scope_type: str = Query("fleet"), scope_id: str = Query("all"),
    workspace: str = Depends(current_workspace),
):
    _check_scope(scope_type, scope_id, workspace)
    return await consumption.summary(scope_type, scope_id, scope_filter(workspace), _fleet_is_yours(request))


@router.get("/consumption/trend", dependencies=_READ)
async def consumption_trend(
    request: Request, scope_type: str = Query("fleet"), scope_id: str = Query("all"),
    workspace: str = Depends(current_workspace),
):
    _check_scope(scope_type, scope_id, workspace)
    return await consumption.trend(scope_type, scope_id, scope_filter(workspace), _fleet_is_yours(request))


@router.get("/consumption/allowances", dependencies=_READ)
async def consumption_allowances(request: Request, workspace: str = Depends(current_workspace)):
    """The allowances the caller may see: their instances and workspaces, and the fleet row for the install org."""
    fleet = _fleet_is_yours(request)

    def visible(row: dict) -> bool:
        if row["scope_type"] == "instance":
            return in_scope(row["scope_id"], workspace)
        if row["scope_type"] == "workspace":
            return workspace_visible(row["scope_id"])
        return fleet

    return {"allowances": [r for r in await consumption.list_allowances() if visible(r)]}


@router.put("/consumption/allowances/{scope_type}/{scope_id}", dependencies=_WRITE)
async def put_allowance(request: Request, scope_type: str, scope_id: str, body: AllowanceBody,
                        workspace: str = Depends(current_workspace)):
    _check_writable(request, scope_type, scope_id, workspace)
    if body.allowance_executions <= 0 or body.period_days <= 0:
        raise HTTPException(status_code=400, detail="allowance_executions and period_days must be positive")
    if (body.baseline_successful is None) != (body.baseline_as_of is None):
        raise HTTPException(status_code=400, detail="baseline_successful and baseline_as_of go together")
    row = await consumption.put_allowance(
        scope_type, scope_id, body.allowance_executions, body.period_start, body.period_days,
        body.baseline_successful, body.baseline_as_of, audit.actor() or "",
    )
    audit.record("consumption.allowance", scope_type=scope_type, scope_id=scope_id,
                 allowance=body.allowance_executions)
    return row


@router.delete("/consumption/allowances/{scope_type}/{scope_id}", dependencies=_WRITE)
async def delete_allowance(request: Request, scope_type: str, scope_id: str,
                           workspace: str = Depends(current_workspace)):
    _check_writable(request, scope_type, scope_id, workspace)
    return {"removed": await consumption.delete_allowance(scope_type, scope_id)}


@router.post("/consumption/refresh", dependencies=_WRITE)
async def consumption_refresh():
    return {"instances": await consumption.refresh_all()}
