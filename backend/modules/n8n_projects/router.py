"""Workspace to n8n project mapping (licensed instances).

Each AGD workspace owns one team project per instance it scopes. Membership
and workflow moves go through the public API with the instance key; member
reads use the owner session (`/rest/projects/{id}` carries relations).
"""

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend import audit, n8n_capabilities, n8n_session, workspace_records
from backend.auth_gate import require_role, require_trusted_request
from backend.config import get_instance_by_id, get_workspace, instance_ids_in, workspace_project
from backend.database import get_db
from backend.modules.n8n_proxy import client
from backend.workspaces import workspace_visible

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/workspaces", tags=["n8n-projects"])
_READ = [Depends(require_trusted_request), Depends(require_role("viewer"))]
_WRITE = [Depends(require_trusted_request), Depends(require_role("operator"))]

# AGD role -> n8n project role
ROLE_MAP = {"viewer": "project:viewer", "operator": "project:editor", "admin": "project:admin"}
ROLE_BACK = {v: k for k, v in ROLE_MAP.items()}


class LinkRequest(BaseModel):
    project_id: Optional[str] = None
    create: bool = False
    name: Optional[str] = None


class Member(BaseModel):
    user_id: str
    role: str  # viewer | operator | admin


class MembersRequest(BaseModel):
    members: list[Member]


class MoveRequest(BaseModel):
    workflow_ids: list[str]


def _ws(workspace_id: str) -> dict:
    ws = get_workspace(workspace_id)
    if not ws or not workspace_visible(workspace_id):
        raise HTTPException(status_code=404, detail=f"Unknown workspace '{workspace_id}'")
    return ws


def _inst(workspace_id: str, instance_id: str) -> dict:
    if instance_id not in instance_ids_in(workspace_id):
        raise HTTPException(status_code=404, detail="Instance is not in this workspace")
    inst = get_instance_by_id(instance_id)
    if not inst:
        raise HTTPException(status_code=404, detail="Instance not found")
    return inst


def _scopes(inst: dict) -> set[str]:
    return set((inst.get("capabilities") or {}).get("key_scopes") or [])


def _support(inst: dict) -> dict[str, Any]:
    """What the record says this instance can do for projects."""
    feature = n8n_capabilities.feature_available(inst, "projects")
    scopes = _scopes(inst)
    return {
        "projects": feature,
        "can_create": "project:create" in scopes,
        "can_manage_members": "project:manageMembers" in scopes,
        "can_move": "workflow:move" in scopes,
        "can_list_users": "user:list" in scopes,
        "reason": ""
        if feature
        else (
            "Capabilities not probed yet" if feature is None else n8n_capabilities.unavailable_reason(inst, "projects")
        ),
    }


def _fail(st: int, body: Any, what: str) -> HTTPException:
    msg = body.get("message") if isinstance(body, dict) else str(body)[:160]
    if st == 403:
        return HTTPException(
            status_code=409, detail=f"n8n refused to {what}: the instance key lacks the scope (mint a new key)"
        )
    return HTTPException(status_code=502, detail=f"n8n answered HTTP {st} on {what}: {msg}")


async def _team_projects(inst: dict) -> list[dict]:
    st, body = await client.api_request(inst, "GET", "/api/v1/projects", params={"limit": 250})
    if st != 200:
        raise _fail(st, body, "list projects")
    data = body.get("data") if isinstance(body, dict) else body
    return [
        {"id": p.get("id"), "name": p.get("name"), "type": p.get("type")}
        for p in (data or [])
        if isinstance(p, dict) and p.get("type") == "team"
    ]


async def _members(inst: dict, project_id: str) -> list[dict]:
    if not n8n_session.has_login(inst):
        return []
    try:
        st, body = await n8n_session.rest(inst, "GET", f"/rest/projects/{project_id}")
    except n8n_session.SessionUnavailable:
        return []
    data = n8n_session.unwrap(body) if st == 200 else {}
    return [
        {
            "user_id": r.get("id"),
            "email": r.get("email"),
            "n8n_role": r.get("role"),
            "role": ROLE_BACK.get(r.get("role"), ""),
        }
        for r in (data.get("relations") or [])
        if isinstance(r, dict)
    ]


@router.get("/{workspace_id}/projects", dependencies=_READ)
async def list_mappings(workspace_id: str):
    """Per instance in the workspace: mapping state and what the key allows. No n8n calls."""
    ws = _ws(workspace_id)
    rows = []
    for iid in instance_ids_in(workspace_id):
        inst = get_instance_by_id(iid) or {}
        rows.append(
            {
                "instance_id": iid,
                "instance_name": inst.get("name", iid),
                "project": workspace_project(workspace_id, iid),
                "support": _support(inst),
            }
        )
    return {"workspace": ws, "instances": rows}


@router.get("/{workspace_id}/projects/{instance_id}", dependencies=_READ)
async def instance_detail(workspace_id: str, instance_id: str):
    """Team projects on the instance, its users, and the mapped project's members and workflows."""
    _ws(workspace_id)
    inst = _inst(workspace_id, instance_id)
    support = _support(inst)
    out: dict[str, Any] = {
        "instance_id": instance_id,
        "project": workspace_project(workspace_id, instance_id),
        "support": support,
        "team_projects": [],
        "users": [],
        "members": [],
        "workflows_inside": [],
        "workflows_outside": [],
    }
    if not support["projects"]:
        return out
    out["team_projects"] = await _team_projects(inst)
    if support["can_list_users"]:
        st, body = await client.api_request(inst, "GET", "/api/v1/users", params={"limit": 250})
        data = body.get("data") if st == 200 and isinstance(body, dict) else []
        out["users"] = [{"id": u.get("id"), "email": u.get("email"), "global_role": u.get("role")} for u in data or []]
    mapped = out["project"]
    if mapped:
        out["members"] = await _members(inst, mapped["id"])
        st, body = await client.api_request(
            inst, "GET", "/api/v1/workflows", params={"limit": 250, "projectId": mapped["id"]}
        )
        inside = {w.get("id") for w in (body.get("data") if st == 200 and isinstance(body, dict) else []) or []}
        st, body = await client.api_request(inst, "GET", "/api/v1/workflows", params={"limit": 250})
        wfs = (body.get("data") if st == 200 and isinstance(body, dict) else []) or []
        for w in wfs:
            row = {"id": w.get("id"), "name": w.get("name"), "active": bool(w.get("active"))}
            (out["workflows_inside"] if w.get("id") in inside else out["workflows_outside"]).append(row)
    return out


@router.put("/{workspace_id}/projects/{instance_id}", dependencies=_WRITE)
async def link_project(workspace_id: str, instance_id: str, req: LinkRequest):
    """Link the workspace to an existing team project, or create one named after the workspace."""
    ws = _ws(workspace_id)
    inst = _inst(workspace_id, instance_id)
    support = _support(inst)
    if not support["projects"]:
        raise HTTPException(status_code=409, detail=support["reason"] or "Projects are not available on this instance")
    if req.create:
        name = (req.name or ws["name"]).strip()
        st, body = await client.api_request(inst, "POST", "/api/v1/projects", json={"name": name})
        if st not in (200, 201):
            raise _fail(st, body, "create the project")
        data = body if isinstance(body, dict) else {}
        project = {"id": str(data.get("id") or ""), "name": data.get("name") or name}
        if not project["id"]:
            # 2.37 answers 201 with an empty body; find it by name
            project = next((p for p in await _team_projects(inst) if p["name"] == name), project)
    else:
        if not req.project_id:
            raise HTTPException(status_code=400, detail="project_id or create=true required")
        project = next((p for p in await _team_projects(inst) if p["id"] == req.project_id), None)
        if not project:
            raise HTTPException(status_code=404, detail="No team project with that id on this instance")
    await workspace_records.set_project(
        await get_db(), workspace_id, instance_id, {"id": project["id"], "name": project["name"]}
    )
    audit.record(
        "workspace.project.linked",
        workspace_id=workspace_id,
        instance_id=instance_id,
        project_id=project["id"],
        created=req.create,
    )
    return {"project": {"id": project["id"], "name": project["name"]}}


@router.delete("/{workspace_id}/projects/{instance_id}", dependencies=_WRITE)
async def unlink_project(workspace_id: str, instance_id: str):
    """Forget the mapping. The n8n project and its workflows are left alone."""
    _ws(workspace_id)
    _inst(workspace_id, instance_id)
    removed = await workspace_records.remove_project(await get_db(), workspace_id, instance_id)
    audit.record("workspace.project.unlinked", workspace_id=workspace_id, instance_id=instance_id, existed=removed)
    return {"unlinked": removed}


@router.put("/{workspace_id}/projects/{instance_id}/members", dependencies=_WRITE)
async def set_members(workspace_id: str, instance_id: str, req: MembersRequest):
    """Replace the project's member list. AGD roles map viewer/operator/admin to project viewer/editor/admin."""
    _ws(workspace_id)
    inst = _inst(workspace_id, instance_id)
    mapped = workspace_project(workspace_id, instance_id)
    if not mapped:
        raise HTTPException(status_code=409, detail="Link a project first")
    relations = []
    for m in req.members:
        if m.role not in ROLE_MAP:
            raise HTTPException(status_code=400, detail=f"role must be one of {', '.join(ROLE_MAP)}")
        relations.append({"userId": m.user_id, "role": ROLE_MAP[m.role]})
    st, body = await client.api_request(
        inst, "PUT", f"/api/v1/projects/{mapped['id']}/users", json={"relations": relations}
    )
    if st not in (200, 201, 204):
        raise _fail(st, body, "set project members")
    audit.record("workspace.project.members", workspace_id=workspace_id, instance_id=instance_id, count=len(relations))
    return {"members": await _members(inst, mapped["id"]), "count": len(relations)}


@router.post("/{workspace_id}/projects/{instance_id}/move", dependencies=_WRITE)
async def move_workflows(workspace_id: str, instance_id: str, req: MoveRequest):
    """Transfer workflows into the mapped project (`PUT /workflows/{id}/transfer`)."""
    _ws(workspace_id)
    inst = _inst(workspace_id, instance_id)
    mapped = workspace_project(workspace_id, instance_id)
    if not mapped:
        raise HTTPException(status_code=409, detail="Link a project first")
    moved, failed = [], []
    for wid in req.workflow_ids:
        st, body = await client.api_request(
            inst, "PUT", f"/api/v1/workflows/{wid}/transfer", json={"destinationProjectId": mapped["id"]}
        )
        (moved if st in (200, 204) else failed).append(
            wid if st in (200, 204) else {"id": wid, "status": st, "error": _fail(st, body, "move").detail}
        )
    audit.record(
        "workspace.project.move",
        workspace_id=workspace_id,
        instance_id=instance_id,
        project_id=mapped["id"],
        moved=len(moved),
        failed=len(failed),
    )
    return {"moved": moved, "failed": failed, "project": mapped}
