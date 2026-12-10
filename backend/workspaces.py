"""Request-scoped workspace and org resolution.

A workspace scopes what a request *sees*. Since login spec phase 6 it is also
a boundary in `local` and `cloud` mode: workspaces belong to an org, a session
resolves only its active org's workspaces, and `all` means that org's
instances. In `edge` mode, and for the admin bearer, `all` stays fleet-wide.

Resolution order: `?workspace=`, then the `X-AGD-Workspace` header, then
`all`. An unknown id, or another org's, is a 400 rather than a silent fall
back to `all`, so a stale browser tab cannot quietly widen its own view.

Scope is never server state: there is no active-workspace mutation and the
backend sets no cookie. Two browsers, two scopes, one install.

Spec: docs/specs/2026-09-07-workspaces-and-tenancy.md,
docs/specs/2026-10-24-login-and-auth.md section 6.3
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Optional

from fastapi import HTTPException, Request
from starlette.requests import HTTPConnection

from backend import audit
from backend.config import (
    ALL_WORKSPACES,
    DEFAULT_WORKSPACE_ID,
    get_active_instance_id,
    get_instance_by_id,
    get_workspace,
    get_workspaces,
    instance_ids_in,
    org_of_instance,
    workspace_of,
)

HEADER = "X-AGD-Workspace"
QUERY_PARAM = "workspace"
# Path value a client sends for "the selected instance". Instance ids are hex tokens, so it cannot collide.
ACTIVE_INSTANCE = "active"

# The org the current request is held to; None = unrestricted (edge mode, admin bearer, machine ingest).
_org: ContextVar[Optional[str]] = ContextVar("agd_scope_org", default=None)


_workspace_grants: ContextVar[frozenset[str] | None] = ContextVar("agd_workspace_grants", default=None)


def set_org(org_id: Optional[str], membership: dict | None = None) -> None:
    """Set once per request by the auth middleware."""
    _org.set(org_id or None)
    grants = None
    if membership is not None and membership.get("org_role") not in ("owner", "admin"):
        roles = membership.get("workspace_roles") or {}
        grants = frozenset(w for w, role in roles.items() if role in ("viewer", "operator", "admin"))
        if membership.get("org_role") != "member":
            grants = frozenset()
        elif "*" in grants:
            grants = None
    _workspace_grants.set(grants)


def can_read_org_wide() -> bool:
    return _workspace_grants.get() is None


def current_org() -> Optional[str]:
    return _org.get()


def request_org(conn: HTTPConnection) -> Optional[str]:
    """The session's active org, or None when the caller is not a session."""
    ctx = conn.scope.get("agd_session") if hasattr(conn, "scope") else None
    return ctx["org_id"] if ctx else None


def workspace_visible(workspace_id: str) -> bool:
    """Exists and belongs to the request's org (any org when unrestricted)."""
    ws = get_workspace(workspace_id)
    if ws is None:
        return False
    org = current_org()
    grants = _workspace_grants.get()
    return (org is None or ws["org_id"] == org) and (grants is None or workspace_id in grants)


def check_workspace(workspace_id: str) -> dict:
    """The workspace record, or a 400 that does not say whether another org owns it."""
    if not workspace_visible(workspace_id):
        raise HTTPException(status_code=400, detail=f"Unknown workspace '{workspace_id}'")
    return get_workspace(workspace_id)


def resolve(request: Request) -> str:
    """The caller's scope for this request: a workspace id, or `all`.

    A member may select only a workspace on their membership; the org's
    others are as unknown to them as another org's.
    """
    ctx = request.scope.get("agd_session")
    set_org(request_org(request), (ctx.get("membership") or {}) if ctx else None)
    raw = (request.query_params.get(QUERY_PARAM) or request.headers.get(HEADER) or "").strip()
    if not raw or raw == ALL_WORKSPACES:
        return ALL_WORKSPACES
    check_workspace(raw)
    ctx = request.scope.get("agd_session") if hasattr(request, "scope") else None
    if ctx is not None:
        from backend.auth import access

        if access.visible_workspaces(ctx, [raw]) == []:
            raise HTTPException(status_code=400, detail=f"Unknown workspace '{raw}'")
    return raw


async def current_workspace(request: Request) -> str:
    """FastAPI dependency. Also records the scope on every audit line of the request."""
    workspace = resolve(request)
    audit.set_scope(workspace)
    return workspace


def org_workspace_ids(org_id: Optional[str]) -> Optional[list[str]]:
    """Workspace ids an org owns; None when unrestricted, or when the org owns every workspace."""
    if org_id is None:
        return None
    every = get_workspaces()
    grants = _workspace_grants.get()
    mine = [w["id"] for w in every if w["org_id"] == org_id and (grants is None or w["id"] in grants)]
    return None if grants is None and len(mine) == len(every) else mine


def scope_filter(workspace: str) -> Optional[list[str]]:
    """Instance ids in scope, or None for fleet-wide.

    None means "no WHERE clause": callers must treat it as unscoped rather than
    as an empty result. An empty list is a real answer (a workspace with no
    instances) and must filter everything out. `all` under a session is the
    org's instances; it is None only when the org owns every workspace, so a
    single-org install keeps its fleet-wide output byte for byte.
    """
    if workspace != ALL_WORKSPACES:
        return instance_ids_in(workspace)
    ids = org_workspace_ids(current_org())
    if ids is None:
        return None
    return [iid for wid in ids for iid in instance_ids_in(wid)]


def in_scope(instance_id: str, workspace: str) -> bool:
    """Whether one instance is visible under a scope."""
    ids = scope_filter(workspace)
    return ids is None or instance_id in ids


def home_workspace(workspace: str) -> str:
    """Where a new instance lands: the scope itself, else the org's first workspace (`default` when unrestricted)."""
    if workspace != ALL_WORKSPACES:
        return workspace
    org = current_org()
    if org is None:
        return DEFAULT_WORKSPACE_ID
    mine = [w for w in get_workspaces(org) if workspace_visible(w["id"])]
    if not mine:
        raise HTTPException(status_code=403, detail="No authorized workspace")
    return mine[0]["id"]


async def instance_path_guard(conn: HTTPConnection) -> None:
    """App-level dependency: an `instance_id` path parameter outside the session's org is a 404."""
    iid = conn.path_params.get("instance_id") if hasattr(conn, "path_params") else None
    org = current_org()
    if not iid or org is None:
        return
    if iid == ACTIVE_INSTANCE:
        # The literal names the request's selected instance; the checks below run on the id it resolves to.
        iid = get_active_instance_id()
        if not iid:
            return
    inst = get_instance_by_id(iid)
    requested = conn.query_params.get(QUERY_PARAM) or conn.headers.get(HEADER) or ALL_WORKSPACES
    if (inst is None or org_of_instance(inst) != org or not workspace_visible(workspace_of(inst))
            or requested not in (ALL_WORKSPACES, workspace_of(inst))):
        raise HTTPException(status_code=404, detail="Instance not found")
