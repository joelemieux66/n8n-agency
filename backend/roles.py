"""Role resolution for a request.

local and cloud mode: the session's membership decides (backend/auth/access.py).
Edge mode has no accounts; identity comes from the edge (Cloudflare Access
headers) or the admin bearer token, mapped onto a role:

  - admin bearer token                          -> admin
  - AGD_REQUIRE_AUTH off (open install)         -> operator, whatever the edge header says
  - edge identity listed in AGD_EDGE_ADMINS     -> admin
  - any other edge identity                     -> operator
  - otherwise                                   -> "" (anonymous, refused)

The admin bearer is admin in every mode.
"""

from __future__ import annotations

from fastapi import HTTPException, Request

from backend.auth_gate import _admin_token_ok, _bearer, edge_identity
from backend.config import settings

ROLES = ("viewer", "operator", "admin")
_ORDER = {"viewer": 1, "operator": 2, "admin": 3}


def edge_admins() -> frozenset[str]:
    """Lower-cased identities that get admin from the edge header."""
    raw = settings.agd_edge_admins or ""
    return frozenset(p.strip().lower() for p in raw.split(",") if p.strip())


def resolve_role(request: Request) -> str:
    """The caller's role, or "" when anonymous under an enforced gate.

    local/cloud mode: the session's membership decides (backend/auth/access.py);
    edge headers grant nothing there. The admin bearer is admin in every mode.
    """
    if _admin_token_ok(request):
        return "admin"
    from backend.auth import access, mode

    if mode.effective() != "edge":
        ctx = request.scope.get("agd_session") if hasattr(request, "scope") else None
        return access.workspace_role(ctx, access.requested_workspace(request))
    if not settings.agd_require_auth:
        # Open install: nothing verifies the edge header, so it names nobody.
        return "operator"
    ident = edge_identity(request)
    if ident:
        return "admin" if ident.lower() in edge_admins() else "operator"
    return ""


def role_on(request: Request, workspace_id: str) -> str:
    """The caller's role on one workspace, whichever workspace the request selected."""
    from backend.auth import access, mode

    if mode.effective() == "edge" or _admin_token_ok(request):
        return resolve_role(request)
    ctx = request.scope.get("agd_session") if hasattr(request, "scope") else None
    return access.workspace_role(ctx, workspace_id)


def install_role(request: Request) -> str:
    """Role for install-wide settings (secrets, licence, reset) in local and cloud mode.

    The admin bearer is admin. A session counts only when its org is the
    install's own org (`default`), so a cloud tenant never reaches them.
    Returns "" in edge mode with no identity, like resolve_role.
    """
    from backend.auth import mode
    from backend.config import DEFAULT_ORG_ID

    role = resolve_role(request)
    if mode.effective() == "edge" or _admin_token_ok(request):
        return role
    ctx = request.scope.get("agd_session") if hasattr(request, "scope") else None
    if not ctx or ctx.get("org_id") != DEFAULT_ORG_ID:
        return ""
    membership = ctx.get("membership") or {}
    if membership.get("org_role") in ("owner", "admin"):
        return "admin"
    if membership.get("org_role") != "member":
        return ""
    grants = membership.get("workspace_roles") or {}
    if "*" not in grants:
        return ""
    # Fleet-wide operational access requires an operator grant on every workspace.
    return min(("operator", *grants.values()), key=lambda value: _ORDER.get(value, 0))


def is_install_admin(request: Request) -> bool:
    """Whether this principal controls installation-wide resources."""
    from backend.auth import mode
    from backend.config import DEFAULT_ORG_ID

    if _admin_token_ok(request):
        return True
    if mode.effective() == "edge":
        return bool(settings.agd_require_auth and edge_identity(request).lower() in edge_admins())
    ctx = request.scope.get("agd_session") or {}
    return (ctx.get("org_id") == DEFAULT_ORG_ID
            and (ctx.get("membership") or {}).get("org_role") in {"owner", "admin"})


# The UI matches these two sentences at the start of a 403 detail (frontend/js/api.js).
INSTALL_ADMIN_DETAIL = "Installation administrator required"
INSTALL_IDENTITY_DETAIL = "Installation identity required"


def open_edge() -> bool:
    """Edge mode with the gate off: every caller is an operator and nobody has an identity."""
    from backend.auth import mode

    return mode.effective() == "edge" and not settings.agd_require_auth


def _open_edge_hint(request: Request) -> str:
    """On an open install, the way to installation authority. Names settings, never a value."""
    if not open_edge():
        return ""
    if not settings.agd_admin_token:
        return (". This install is open (edge mode, AGD_REQUIRE_AUTH off) and AGD_ADMIN_TOKEN is not set: "
                "set AGD_ADMIN_TOKEN and send it as a bearer, or set AGD_AUTH_MODE=local and sign in")
    if _bearer(request):
        return ". The bearer sent is not the configured AGD_ADMIN_TOKEN"
    return (". This install is open (edge mode, AGD_REQUIRE_AUTH off): send the AGD_ADMIN_TOKEN bearer, "
            "or set AGD_AUTH_MODE=local and sign in")


def admin_access(request: Request) -> dict:
    """What the UI needs to offer the admin token unlock on an open install. Booleans only."""
    out = {"open_edge": open_edge(), "install_admin": is_install_admin(request)}
    if out["open_edge"]:
        out["admin_token_configured"] = bool(settings.agd_admin_token)
    return out


async def require_install_admin(request: Request) -> None:
    if is_install_admin(request):
        return
    raise HTTPException(status_code=403, detail=INSTALL_ADMIN_DETAIL + _open_edge_hint(request))


def is_secret_reference(value) -> bool:
    """A `$NAME` reference into the secret store, or a value encrypted with the installation key."""
    return isinstance(value, str) and value.strip().startswith(("$", "fernet:", "enc:"))


async def authorize_secret_references(request: Request, *values) -> None:
    """403 unless the caller is an installation administrator, when any value selects a stored secret.

    Every route that takes a reference from a request and later resolves it calls this first.
    """
    if any(is_secret_reference(value) for value in values):
        await require_install_admin(request)


def require_install_role(minimum: str):
    """Require installation-level authority independent of the selected workspace."""
    if minimum not in ROLES:
        raise ValueError(f"unknown role {minimum!r}")

    async def _dep(request: Request) -> None:
        from backend.auth import mode

        if minimum == "admin":
            await require_install_admin(request)
            return
        if (mode.effective() == "edge" and not _admin_token_ok(request)
                and not (settings.agd_require_auth and edge_identity(request))):
            raise HTTPException(status_code=403, detail=INSTALL_IDENTITY_DETAIL + _open_edge_hint(request))
        role = install_role(request)
        if not role:
            raise HTTPException(status_code=403, detail="Requires a member of the install's organization")
        if not has_role(role, minimum):
            raise HTTPException(status_code=403, detail=f"Requires the {minimum} role")

    return _dep


def require_install_org(minimum: str):
    """Data that carries no org (LLM Cost, alert routing): only the install's own organization reaches it.

    Edge mode has a single organization, so the plain role decides there, open installs included. In local and
    cloud mode the caller must be the admin bearer or a member of the install's org with `minimum`, so a tenant's
    own org owner cannot read or change what every org shares.
    """
    if minimum not in ROLES:
        raise ValueError(f"unknown role {minimum!r}")
    plain = require_role(minimum)

    async def _dep(request: Request) -> str:
        from backend.auth import mode

        if mode.effective() == "edge":
            return await plain(request)
        if not resolve_role(request):
            raise HTTPException(status_code=401, detail="Authentication required")
        role = install_role(request)
        if not role:
            raise HTTPException(status_code=403, detail="Requires a member of the install's organization")
        if not has_role(role, minimum):
            raise HTTPException(status_code=403, detail=f"Requires the {minimum} role")
        return role

    return _dep


def has_role(role: str, minimum: str) -> bool:
    return _ORDER.get(role, 0) >= _ORDER.get(minimum, 0)


def require_role(minimum: str):
    """FastAPI dependency: 401 when anonymous, 403 below `minimum`."""
    if minimum not in ROLES:
        raise ValueError(f"unknown role {minimum!r}")

    async def _dep(request: Request) -> str:
        role = resolve_role(request)
        if not role:
            raise HTTPException(status_code=401, detail="Authentication required")
        if not has_role(role, minimum):
            raise HTTPException(status_code=403, detail=f"Requires the {minimum} role")
        return role

    return _dep
