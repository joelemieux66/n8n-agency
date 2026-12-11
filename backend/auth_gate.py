"""In-app auth gate for privileged routes (F2).

Today AgeniusDesk trusts edge auth (Cloudflare Access) as the boundary —
privileged routes carry no in-app check (see docs/security.md). That is correct
behind the Access-gated tunnel but unsafe on a naked `0.0.0.0:3000` bind.

This module adds an OPT-IN gate, default OFF (zero behavior change). When
`AGD_REQUIRE_AUTH=true`, privileged routes require either:
  - a recognized edge-auth header (`Cf-Access-Authenticated-User-Email` or
    `X-Forwarded-User`, injected by the trusted reverse proxy), OR
  - the configured `AGD_ADMIN_TOKEN` as a `Authorization: Bearer <token>`.

Apply as a router-level dependency:

    from backend.auth_gate import require_trusted_request
    router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_trusted_request)])

When the flag is off the dependency is a no-op, so it is safe to attach
everywhere now and flip enforcement on later with one env var.

"""

from __future__ import annotations

import hmac
import logging

from fastapi import HTTPException, Request

from backend.config import settings

logger = logging.getLogger(__name__)

# Headers a trusted edge proxy injects to assert an authenticated user. We trust
# these only because, in the supported deployment, the app is reachable solely
# through the Access-gated tunnel that sets them.
_EDGE_HEADERS = ("cf-access-authenticated-user-email", "x-forwarded-user")


EDGE_SECRET_HEADER = "x-agd-edge-secret"


def _edge_secret_ok(request: Request) -> bool:
    """Whether the request came through the proxy that holds `AGD_EDGE_SECRET`. True when no secret is set."""
    secret = settings.agd_edge_secret
    if not secret:
        return True
    supplied = request.headers.get(EDGE_SECRET_HEADER) or ""
    return bool(supplied) and hmac.compare_digest(supplied.encode(), secret.encode())


def edge_identity(request: Request) -> str:
    """Return the edge-authenticated user id from trusted headers, or "".

    With `AGD_EDGE_SECRET` set, the headers count only when the request also carries the proxy's secret.
    """
    if not _edge_secret_ok(request):
        return ""
    for header in _EDGE_HEADERS:
        value = (request.headers.get(header) or "").strip()
        if value:
            return value
    return ""


def _bearer(request: Request) -> str:
    auth = request.headers.get("authorization") or ""
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return ""


def _admin_token_ok(request: Request) -> bool:
    """Whether the request carries the admin bearer. Compared in constant time."""
    token = settings.agd_admin_token
    supplied = _bearer(request)
    return bool(token) and bool(supplied) and hmac.compare_digest(supplied.encode(), token.encode())


async def require_trusted_request(request: Request) -> None:
    """FastAPI dependency gating a privileged route.

    No-op when `AGD_REQUIRE_AUTH` is false (default). When true, allow the
    request only if it carries a recognized edge-auth header or the admin token;
    otherwise raise 401.
    """
    from backend.auth import mode

    if mode.effective() != "edge":
        # Accounts mode: a live session or the admin bearer (service principal).
        if request.scope.get("agd_session") is not None or _admin_token_ok(request):
            return
        raise HTTPException(status_code=401, detail="login_required")
    if not settings.agd_require_auth:
        return  # gate disabled; edge auth is the boundary
    if edge_identity(request) or _admin_token_ok(request):
        return
    raise HTTPException(status_code=401, detail="Authentication required")


def edge_auth_present_anywhere() -> bool:
    """Best-effort hint for the startup warning: is an edge-auth env configured?

    We can't know per-request at startup, so this is intentionally conservative —
    it only reports whether the operator wired an admin token as a fallback.
    """
    return bool(settings.agd_admin_token)


# ── Identity shim for the community-module runtime ──────────────────────────
# The vendored CE module system (modules router, identity middleware, host
# bridge) expects the CE account-model helpers below. They resolve through
# backend/roles.py: a session in local and cloud mode, an edge identity or the
# admin bearer token in edge mode, become a user dict carrying a role.

_ROLE_ORDER = {"viewer": 1, "operator": 2, "admin": 3}


def login_enforced() -> bool:
    """Whether an identity is required. Mirrors the AGD_REQUIRE_AUTH gate."""
    return bool(settings.agd_require_auth)


async def current_user(request: Request) -> dict | None:
    """The caller as a CE-shaped user dict, or None when anonymous.

    Keys match CE's account model (username, user_id, source, role, email) so
    vendored code reads them unchanged. Sources: "token" for the admin bearer,
    "edge" for a proxy-asserted identity, "open" when the gate is off.

    Login spec phase 0 adds the org shape: org_id (always "default" in edge
    mode), org_role ("owner" for the admin token and listed edge admins,
    "member" otherwise), workspace_role (same as role) and auth_method.
    """
    from backend.roles import resolve_role

    role = resolve_role(request)
    if not role:
        return None
    ctx = request.scope.get("agd_session") if hasattr(request, "scope") else None
    if ctx is not None and not _admin_token_ok(request):
        from backend.auth import mode

        if mode.effective() != "edge":
            primary = next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), None)
            m = ctx.get("membership") or {}
            return {
                "username": primary or ctx["user"]["id"],
                "user_id": ctx["user"]["id"],
                "source": "session",
                "role": role,
                "email": primary,
                "org_id": ctx["org_id"],
                "org_role": m.get("org_role"),
                "workspace_role": role,
                "auth_method": ctx["session"]["auth_method"],
                "session_id": ctx["session"]["id"],
            }
    ident = edge_identity(request)
    if _admin_token_ok(request):
        name, source, email = "admin-token", "token", None
    elif ident:
        name, source, email = ident, "edge", (ident if "@" in ident else None)
    else:
        name, source, email = "anonymous", "open", None
    return {
        "username": name,
        "user_id": name,
        "source": source,
        "role": role,
        "email": email,
        "org_id": "default",
        "org_role": "owner" if role == "admin" else "member",
        "workspace_role": role,
        "auth_method": source,
    }


def role_at_least(user: dict | None, min_role: str) -> bool:
    """True if `user` carries at least `min_role`. None never qualifies."""
    if user is None:
        return False
    threshold = _ROLE_ORDER.get(min_role, 3)
    return _ROLE_ORDER.get(user.get("role", "viewer"), 0) >= threshold


def require_agents_enabled() -> None:
    """404 when the agent features are off: AGD_AGENTS_ENABLED=false, or unset with no langgraph extra."""
    from backend.config import agents_enabled

    if not agents_enabled():
        raise HTTPException(status_code=404, detail="agents_disabled")


def require_role(min_role: str):
    """Dependency requiring an identity of at least `min_role`.

    Returns the user dict. With the gate off every caller is an operator, so
    viewer and operator routes stay open and admin routes need the token.
    AGD_EDGE_ADMINS counts only with the gate on.
    """
    threshold = _ROLE_ORDER.get(min_role, 3)

    async def _dep(request: Request) -> dict | None:
        user = await current_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        if _ROLE_ORDER.get(user.get("role", "viewer"), 0) < threshold:
            raise HTTPException(status_code=403, detail="Insufficient role")
        return user

    return _dep
