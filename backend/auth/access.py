"""Role resolution for a session (spec section 7).

Org owner/admin -> workspace admin everywhere. member -> the membership's
entry for the active workspace, else its `*` entry. `all` -> the lowest role
across entries. No membership -> no workspace access.
"""

from __future__ import annotations

from starlette.requests import Request

ORDER = {"viewer": 1, "operator": 2, "admin": 3}


def requested_workspace(request: Request) -> str:
    """Same precedence and normalisation as backend.workspaces.current_workspace, without validation.

    The role lookup and the scope must read the same string: a padded id that
    missed its own grant here and still resolved to the workspace there would
    hand the caller the wildcard role on it.
    """
    raw = (request.query_params.get("workspace") or request.headers.get("x-agd-workspace") or "").strip()
    return raw or "all"


def workspace_role(ctx: dict | None, workspace: str) -> str:
    """"viewer" | "operator" | "admin" | "" for a session context and a workspace id."""
    if not ctx or not ctx.get("membership"):
        return ""
    m = ctx["membership"]
    org_role = m.get("org_role", "")
    if org_role in ("owner", "admin"):
        return "admin"
    if org_role != "member":
        return ""
    roles: dict[str, str] = m.get("workspace_roles") or {}
    if workspace == "all":
        values = [r for r in roles.values() if r in ORDER]
        return min(values, key=lambda r: ORDER[r]) if values else ""
    role = roles.get(workspace) or roles.get("*") or ""
    return role if role in ORDER else ""


def visible_workspaces(ctx: dict | None, all_ids: list[str]) -> list[str] | None:
    """Workspace ids a member may see; None means every workspace (org admin or owner)."""
    if not ctx or not ctx.get("membership"):
        return []
    m = ctx["membership"]
    if m.get("org_role") in ("owner", "admin"):
        return None
    roles = m.get("workspace_roles") or {}
    if "*" in roles:
        return None
    return [w for w in all_ids if w in roles]
