"""Workflow promotion API — move workflows between registered n8n instances."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend.auth_gate import require_trusted_request
from backend.config import get_instance_by_id, org_of_instance, workspace_of
from backend.modules.n8n_promote import promote as promote_svc
from backend.modules.n8n_promote import storage
from backend.roles import has_role, require_install_role, require_role
from backend.workspaces import current_org, current_workspace, scope_filter, workspace_visible

router = APIRouter(prefix="/api/promote", tags=["promote"],
                   dependencies=[Depends(require_trusted_request), Depends(current_workspace),
                                 Depends(require_role("viewer"))])
_write = [Depends(require_role("operator"))]
# Provisioning copies a secret from the installation's store into an instance,
# the same act as the credential mirror: an operator of the install's own org only.
_provision = [*_write, Depends(require_install_role("operator"))]


def _authorize_instance(request: Request, instance_id: str, minimum: str) -> None:
    """Hold an instance id from the request body to the caller's org, workspaces and role.

    The app-level guard only sees an `instance_id` path parameter, and the
    router-level role is the one on the selected workspace, which need not be the
    workspace this instance lives in. Unrestricted callers (edge mode, the admin
    bearer) pass: they have no org to be held to.
    """
    org = current_org()
    if org is None:
        return
    inst = get_instance_by_id(instance_id)
    if inst is None or org_of_instance(inst) != org or not workspace_visible(workspace_of(inst)):
        raise HTTPException(status_code=404, detail="Instance not found")
    from backend.auth import access

    role = access.workspace_role(request.scope.get("agd_session"), workspace_of(inst))
    if not has_role(role, minimum):
        raise HTTPException(status_code=403, detail=f"Requires the {minimum} role on the instance's workspace")


class PreflightRequest(BaseModel):
    source_instance_id: str
    target_instance_id: str
    workflow_ids: list[str] = Field(default_factory=list)


class AutoProvisionRequest(BaseModel):
    target_instance_id: str
    # each: {cred_type, source_id, name}
    credentials: list[dict] = Field(default_factory=list)
    # optional source_id -> secret_name overrides (resolves ambiguous rows)
    secret_choices: dict[str, str] = Field(default_factory=dict)


class PromoteRequest(BaseModel):
    source_instance_id: str
    target_instance_id: str
    workflow_ids: list[str] = Field(default_factory=list)
    # source-cred-id -> target-cred-id, and optional target display names.
    cred_map: dict[str, str] = Field(default_factory=dict)
    cred_names: dict[str, str] = Field(default_factory=dict)
    activate: bool = False
    name_suffix: str = ""
    dry_run: bool = False
    # Update a same-named target workflow in place instead of refusing it.
    replace: bool = False


@router.get("/workflows/{instance_id}")
async def list_workflows(instance_id: str):
    result = await promote_svc.list_instance_workflows(instance_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error", "instance not found"))
    return result


@router.post("/preflight", dependencies=_write)
async def preflight(req: PreflightRequest, request: Request):
    if not req.workflow_ids:
        raise HTTPException(status_code=400, detail="No workflows selected.")
    _authorize_instance(request, req.source_instance_id, "viewer")
    _authorize_instance(request, req.target_instance_id, "operator")
    result = await promote_svc.preflight(
        req.source_instance_id, req.target_instance_id, req.workflow_ids
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "preflight failed"))
    return result


@router.post("/auto-provision", dependencies=_provision)
async def auto_provision(req: AutoProvisionRequest, request: Request):
    if not req.credentials:
        raise HTTPException(status_code=400, detail="No credentials to provision.")
    _authorize_instance(request, req.target_instance_id, "operator")
    result = await promote_svc.auto_provision_credentials(
        req.target_instance_id, req.credentials, req.secret_choices
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "auto-provision failed"))
    return result


@router.post("/run", dependencies=_write)
async def run(req: PromoteRequest, request: Request):
    if not req.workflow_ids:
        raise HTTPException(status_code=400, detail="No workflows selected.")
    _authorize_instance(request, req.source_instance_id, "viewer")
    _authorize_instance(request, req.target_instance_id, "operator")
    result = await promote_svc.promote(
        req.source_instance_id,
        req.target_instance_id,
        req.workflow_ids,
        cred_map=req.cred_map,
        cred_names=req.cred_names,
        activate=req.activate,
        name_suffix=req.name_suffix,
        dry_run=req.dry_run,
        replace=req.replace,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "promote failed"))
    return result


@router.get("/runs")
async def list_runs(limit: int = 50, workspace: str = Depends(current_workspace)):
    return {"runs": await storage.list_runs(limit, scope_filter(workspace)), "workspace": workspace}


@router.get("/runs/{run_id}")
async def get_run(run_id: str, workspace: str = Depends(current_workspace)):
    run = await storage.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="promotion run not found")
    ids = scope_filter(workspace)
    if ids is not None and run["source_instance_id"] not in ids and run["target_instance_id"] not in ids:
        raise HTTPException(status_code=404, detail="promotion run not found")
    return run


@router.post("/runs/{run_id}/rollback", dependencies=_write)
async def rollback_run(run_id: str, request: Request):
    run = await storage.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="promotion run not found")
    try:
        _authorize_instance(request, run["target_instance_id"], "operator")
    except HTTPException as e:
        if e.status_code == 404:  # another org's run is as unknown as a missing one
            raise HTTPException(status_code=404, detail="promotion run not found") from None
        raise
    result = await promote_svc.rollback(run_id)
    if not result.get("ok"):
        code = 404 if "not found" in result.get("error", "") else 400
        raise HTTPException(status_code=code, detail=result.get("error", "rollback failed"))
    return result
