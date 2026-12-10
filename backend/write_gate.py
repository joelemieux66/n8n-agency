"""App-level default for writes (issue #16).

Every POST, PUT, PATCH and DELETE under /api/ needs at least the operator role
unless the route is listed in WRITE_OPT_OUT. The dependency is attached to the
app in backend/main.py, so a new route is covered without asking for it. A
route's own dependencies run after this one and can only ask for more.

The role comes from what the request already carries: the session the
middleware resolved, the admin bearer, the edge identity, or the identity the
community-module middleware set. No database read happens here.
"""

from __future__ import annotations

import re

from fastapi import HTTPException
from starlette.requests import HTTPConnection

from backend.roles import has_role, resolve_role

DEFAULT_WRITE_ROLE = "operator"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# (method, path template) -> why the operator default does not apply.
# tests/test_viewer_write_routes.py fails when an entry names no route, and when
# a viewer gets past a write route that is not listed here.
WRITE_OPT_OUT: dict[tuple[str, str], str] = {
    # Ingest: the caller is a machine with a token, never a session.
    ("POST", "/api/errors/webhook"): "ingest token (webhook_guard)",
    ("POST", "/api/messages/webhook"): "ingest token (webhook_guard)",
    ("POST", "/api/otel/v1/traces"): "OTLP token (observability ingest guard)",
    ("POST", "/api/llm-cost/ingest"): "per-device token",
    ("POST", "/api/n8n/events/ingest/{instance_id}"): "per-instance ingest secret",
    # Sign-in and account recovery: no session exists yet.
    ("POST", "/api/auth/setup"): "first owner, only while no account exists",
    ("POST", "/api/auth/signup"): "cloud signup, no session yet",
    ("POST", "/api/auth/signup/complete"): "cloud signup, proven by the mailbox token",
    ("POST", "/api/auth/signup/resend"): "cloud signup, no session yet",
    ("POST", "/api/auth/lookup"): "login page routing, no session yet",
    ("POST", "/api/auth/login"): "sign-in",
    ("POST", "/api/auth/mfa/verify"): "second step of sign-in",
    ("POST", "/api/auth/password/forgot"): "password reset request, no session",
    ("POST", "/api/auth/password/reset"): "password reset, proven by the mailed token",
    ("POST", "/api/auth/invites/preview"): "invite page, proven by the invite token",
    ("POST", "/api/auth/invites/accept"): "invite acceptance, proven by the invite token",
    ("POST", "/api/auth/saml/{org}/acs"): "IdP-posted SAML assertion, proven by its signature",
    ("POST", "/api/auth/saml/{org}/slo"): "IdP-posted SAML logout, proven by its signature",
    # The caller's own account. Every role may manage it.
    ("POST", "/api/auth/logout"): "ends the caller's own session",
    ("POST", "/api/auth/reauth"): "step-up on the caller's own session",
    ("POST", "/api/auth/org"): "switches the caller's own session to another of their orgs",
    ("PATCH", "/api/auth/me"): "the caller's own profile",
    ("DELETE", "/api/auth/sessions/{session_prefix}"): "revokes one of the caller's own sessions",
    ("DELETE", "/api/auth/identities/{provider}"): "unlinks one of the caller's own sign-in identities",
    ("POST", "/api/auth/password/change"): "the caller's own password",
    ("POST", "/api/auth/verify/send"): "verification mail to the caller's own address",
    ("POST", "/api/auth/email/change"): "the caller's own email address",
    ("POST", "/api/auth/email/remove-alias"): "the caller's own email alias",
    ("POST", "/api/auth/mfa/enroll"): "the caller's own MFA",
    ("POST", "/api/auth/mfa/confirm"): "the caller's own MFA",
    ("POST", "/api/auth/mfa/disable"): "the caller's own MFA",
    ("POST", "/api/auth/mfa/recovery/regenerate"): "the caller's own MFA recovery codes",
    # Org membership of the caller. Every other /api/orgs write needs org owner or admin, who pass the default.
    ("POST", "/api/orgs"): "cloud: any signed-in user may create an org",
    ("POST", "/api/orgs/{org}/leave"): "ends the caller's own membership",
    # Authorized by an installation API key with the admin scope (X-API-Key), not by the session role.
    ("POST", "/api/agents/{slug}/bindings"): "installation API key, admin scope",
    ("POST", "/api/agents/{slug}/bindings/{category}"): "installation API key, admin scope",
    ("POST", "/api/agents/{slug}/bindings/resolve"): "installation API key, admin scope",
    ("DELETE", "/api/agents/{slug}/bindings/{category}/{alias}"): "installation API key, admin scope",
    # The caller's own view. Nothing shared changes.
    ("POST", "/api/n8n/instances/{instance_id}/activate"): "selects the caller's own active instance (cookie)",
    ("POST", "/api/insights/refresh"): "drops the caller's org's cached insights; no stored state",
    ("POST", "/api/telemetry/terminal/session"): "usage counter posted when the Terminal view opens",
}

# Sub-apps mounted under /api/. App-level dependencies do not reach a mount, so each carries its own check.
MOUNTED_APPS: dict[str, str] = {
    "/api/v1": "public API: X-API-Key with scopes on every route (modules/public_api/auth.py)",
    "/api/mcp-dashboard": "dashboard MCP server: its token or an installation admin (dashboard_mcp/server.py)",
}


def _pattern(template: str) -> re.Pattern[str]:
    """A path template as a regex: `{name}` is one segment, `{name:path}` is the rest."""
    out = []
    for part in re.split(r"(\{[^}]+\})", template):
        if part.startswith("{"):
            out.append(".+" if part.endswith(":path}") else "[^/]+")
        else:
            out.append(re.escape(part))
    return re.compile("".join(out))


_LITERAL = frozenset(key for key in WRITE_OPT_OUT if "{" not in key[1])
_TEMPLATED = tuple((method, _pattern(path)) for method, path in WRITE_OPT_OUT if "{" in path)


def opted_out(method: str, path: str) -> bool:
    """Whether this method and concrete request path is a listed route."""
    if (method, path) in _LITERAL:
        return True
    return any(m == method and rx.fullmatch(path) for m, rx in _TEMPLATED)


async def require_write_role(conn: HTTPConnection) -> None:
    """App-level dependency: 401 when anonymous, 403 below operator, on any /api/ write that is not opted out."""
    if conn.scope.get("type") != "http":
        return
    method = conn.scope.get("method", "GET")
    path = conn.url.path
    if method in SAFE_METHODS or not path.startswith("/api/"):
        return
    # A community-module route: the module middleware already resolved the installation role.
    identity = conn.scope.get("agd_identity")
    role = identity.get("role", "") if identity else resolve_role(conn)
    if has_role(role, DEFAULT_WRITE_ROLE) or opted_out(method, path):
        return
    if not role:
        raise HTTPException(status_code=401, detail="Authentication required")
    raise HTTPException(status_code=403, detail=f"Requires the {DEFAULT_WRITE_ROLE} role")
