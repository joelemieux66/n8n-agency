"""Workspace API routes.

Reads are open to anyone who can see the dashboard: the switcher has to show
the scopes you can switch to. Since login spec phase 6 a workspace belongs to
an org: a session lists, creates and edits only its active org's workspaces,
and a member sees the ones on their membership. Mutations are operator-gated
and audited like every other config change.

Spec: docs/specs/2026-09-07-workspaces-and-tenancy.md
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend import audit, workspace_records
from backend.auth import access
from backend.auth_gate import require_role
from backend.colors import Color
from backend.config import DEFAULT_ORG_ID, get_instances, get_workspaces, workspace_of
from backend.database import get_db
from backend.roles import has_role, role_on
from backend.workspaces import check_workspace, current_workspace, request_org

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])


class WorkspaceRequest(BaseModel):
    name: str
    color: Color = ""


def _operator_on(request: Request, workspace_id: str) -> None:
    """The route's role check reads the selected workspace; a change needs the role on the one changed."""
    if not has_role(role_on(request, workspace_id), "operator"):
        raise HTTPException(status_code=403, detail="Requires the operator role on this workspace")


def _counts() -> dict[str, int]:
    counts: dict[str, int] = {}
    for inst in get_instances():
        wid = workspace_of(inst)
        counts[wid] = counts.get(wid, 0) + 1
    return counts


def _visible(request: Request) -> list[dict]:
    """The org's workspaces; a member sees only the ones on their membership."""
    rows = get_workspaces(request_org(request))
    ctx = request.scope.get("agd_session")
    allowed = access.visible_workspaces(ctx, [w["id"] for w in rows]) if ctx else None
    return rows if allowed is None else [w for w in rows if w["id"] in allowed]


@router.get("")
async def list_workspaces(request: Request, workspace: str = Depends(current_workspace)):
    """The caller's workspaces with their instance counts, plus the current scope."""
    counts = _counts()
    workspaces = [{**ws, "instance_count": counts.get(ws["id"], 0)} for ws in _visible(request)]
    return {"workspaces": workspaces, "current": workspace}


@router.post("", dependencies=[Depends(require_role("operator"))])
async def create_workspace(req: WorkspaceRequest, request: Request):
    """Create a workspace in the caller's org. The id is derived from the name (`Acme` -> `ws_acme`)."""
    org = request_org(request) or DEFAULT_ORG_ID
    try:
        ws = await workspace_records.create(await get_db(), org_id=org, name=req.name, color=req.color)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit.record("workspace.created", workspace_id=ws["id"], org_id=org, name=ws["name"])
    return {"workspace": {**ws, "instance_count": 0}}


@router.put("/{workspace_id}", dependencies=[Depends(require_role("operator"))])
async def update_workspace(workspace_id: str, req: WorkspaceRequest, request: Request):
    """Rename or recolour a workspace, `default` included."""
    check_workspace(workspace_id)
    _operator_on(request, workspace_id)
    try:
        ws = await workspace_records.update(await get_db(), workspace_id, name=req.name, color=req.color)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit.record("workspace.updated", workspace_id=workspace_id, name=ws["name"])
    return {"workspace": {**ws, "instance_count": _counts().get(workspace_id, 0)}}


@router.delete("/{workspace_id}", dependencies=[Depends(require_role("operator"))])
async def remove_workspace(workspace_id: str, request: Request):
    """Retire a workspace. Refused for `default`, an org's last workspace, and while it holds instances."""
    check_workspace(workspace_id)
    _operator_on(request, workspace_id)
    try:
        await workspace_records.archive(await get_db(), workspace_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit.record("workspace.deleted", workspace_id=workspace_id)
    return {"success": True}
