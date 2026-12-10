"""Per-request session resolution, the local-mode login gate and CSRF (spec sections 6.1, 6.4).

Runs outermost. Attaches `request.scope["agd_session"]` =
{session, user, membership, emails} or None. In `local`/`cloud` mode an `/api/*`
request with neither a session, the admin bearer, nor a listed open path
answers 401 `login_required`. In `edge` mode with `AGD_REQUIRE_AUTH` the same
paths need an edge identity header or the admin bearer. Unsafe methods with a session cookie must carry
an Origin (or Referer) equal to the app origin; API-key and bearer callers
send no cookie and skip the check.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection, Request

from backend.auth import mfa, mode, sessions, store
from backend.auth.cors import allowed_origins, origin_of
from backend.config import settings

logger = logging.getLogger(__name__)

# Paths that authenticate on their own (token, API key) or must be reachable without a session.
OPEN_PREFIXES = (
    "/api/auth/",
    "/api/v1/",
    "/api/mcp-dashboard",
    "/api/otel/v1",
    "/api/llm-cost/ingest",
    "/api/errors/webhook",
    "/api/messages/webhook",
    "/api/n8n/events/ingest/",
)
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
# Auth methods that `sso_mode = required` closes for verified-domain addresses (social is not org SSO).
PASSWORD_CLASS = ("password", "google", "microsoft", "github")
# IdP-posted SAML messages: cross-site by design, proven by their XML signature.
CSRF_EXEMPT_SUFFIXES = ("/acs", "/slo")


def login_enforced() -> bool:
    return mode.effective() != "edge"


def is_open(path: str) -> bool:
    return any(path == p.rstrip("/") or path.startswith(p) for p in OPEN_PREFIXES)


def _bearer_ok(request: Request) -> bool:
    from backend.auth_gate import _admin_token_ok

    return _admin_token_ok(request)


def _internal_ok(request: Request) -> bool:
    """A host self-call from the module runtime (never a browser)."""
    try:
        from backend.modules._runtime import identity as _identity

        return _identity._internal_role(request) is not None
    except Exception:
        return False


def edge_refused(request: Request) -> bool:
    """Edge mode with AGD_REQUIRE_AUTH: an /api/* call with no identity on a path that is not open."""
    path = request.url.path
    if not settings.agd_require_auth or not path.startswith("/api/") or is_open(path):
        return False
    if request.method == "OPTIONS":
        return False
    from backend.auth_gate import edge_identity

    return not (edge_identity(request) or _bearer_ok(request) or _internal_ok(request))


async def load_session(request: HTTPConnection, *, passive: bool = False) -> dict | None:
    """Resolve the cookie into {session, user, membership, emails}, or None."""
    raw = request.cookies.get(sessions.cookie_name())
    if not raw:
        return None
    from backend.database import get_db

    db = await get_db()
    sess = await sessions.load(db, raw)
    if sess is None:
        return None
    user = await store.get_user(db, sess["user_id"])
    if user is None or user.get("status") != "active":
        return None
    org_id = sess.get("active_org_id") or store.DEFAULT_ORG
    org = sess.pop("_org", None) or await store.get_org(db, org_id)
    membership = await store.membership(db, org_id, sess["user_id"])
    if membership is None and sess.get("idp_id"):
        return None
    if membership is None and mode.is_cloud() and not passive:
        # Removed from the active org: land on another membership (cloud), else carry on with none.
        others = await store.memberships_of(db, sess["user_id"])
        if others:
            org_id = others[0]["org_id"]
            await sessions.set_active_org(db, sess["id"], org_id)
            sess["active_org_id"] = org_id
            org = await store.get_org(db, org_id)
            membership = await store.membership(db, org_id, sess["user_id"])
    emails = await store.emails_of(db, sess["user_id"])
    if sess["auth_method"] in PASSWORD_CLASS and org is not None:
        from backend.auth import sso

        if await sso.password_blocked(db, org, (membership or {}).get("org_role"), emails):
            # sso_mode became required after this session was created (spec 5.4).
            await sessions.revoke(db, sess["id"], "sso_required")
            return None
    if not passive:
        await sessions.touch(db, sess)
    return {"session": sess, "user": user, "membership": membership, "emails": emails, "org_id": org_id, "org": org}


def csrf_exempt(path: str) -> bool:
    return path.startswith("/api/auth/saml/") and path.endswith(CSRF_EXEMPT_SUFFIXES)


def csrf_ok(request: Request) -> bool:
    """Origin (else Referer) must match an allowed origin, the request's own host, or the trusted forwarded host."""
    origin = request.headers.get("origin") or ""
    if not origin:
        ref = request.headers.get("referer") or ""
        origin = origin_of(ref) if ref else ""
    if not origin:
        return False
    origin = origin.lower().rstrip("/")
    allowed = set(allowed_origins())
    parts = urlsplit(str(request.url))
    allowed.add(f"{parts.scheme}://{parts.netloc}".lower())
    forwarded_host = _forwarded_host(request)
    if forwarded_host:
        proto = request.headers.get("x-forwarded-proto") or parts.scheme
        allowed.add(f"{proto}://{forwarded_host}".lower())
    return origin in allowed


def _forwarded_host(conn: HTTPConnection) -> str:
    """X-Forwarded-Host, read only behind a configured proxy (AGD_TRUST_FORWARDED_FOR)."""
    if not settings.agd_trust_forwarded_for:
        return ""
    return (conn.headers.get("x-forwarded-host") or "").split(",")[0].strip().lower()


def ws_origin_ok(conn: HTTPConnection) -> bool:
    """A WebSocket upgrade with an Origin must come from the app's own origin.

    Allowed: AGD_PUBLIC_URL, AGD_CORS_EXTRA_ORIGINS, the request's Host, and
    X-Forwarded-Host behind a configured proxy. No Origin header passes: a
    browser always sends one.
    """
    origin = (conn.headers.get("origin") or "").strip().lower().rstrip("/")
    if not origin:
        return True
    if origin in allowed_origins():
        return True
    host = urlsplit(origin).netloc
    if not host:
        return False
    return host in ((conn.headers.get("host") or "").strip().lower(), _forwarded_host(conn))


def _set_request_org(org_id: str | None, membership: dict | None = None) -> None:
    """The org this request is held to: scope resolution (backend/workspaces.py) and the audit line."""
    from backend import audit, workspaces

    workspaces.set_org(org_id, membership)
    audit.set_org(org_id)


async def apply(request: Request) -> JSONResponse | None:
    """Middleware body. Returns a response to short-circuit, else None after setting scope."""
    request.scope["agd_session"] = None
    _set_request_org(None)
    path = request.url.path
    enforced = login_enforced()
    if not enforced and edge_refused(request):
        return JSONResponse({"detail": "Authentication required"}, status_code=401)
    if not enforced and not request.cookies.get(sessions.cookie_name()):
        return None
    try:
        ctx = await load_session(request)
    except Exception as e:
        logger.exception("session load failed: %s", e)
        ctx = None
    request.scope["agd_session"] = ctx
    _set_request_org(ctx["org_id"] if ctx else None, (ctx.get("membership") or {}) if ctx else None)

    if (ctx is not None and request.method not in SAFE_METHODS and path.startswith("/api/")
            and not csrf_exempt(path) and not csrf_ok(request)):
        return JSONResponse({"detail": "csrf_origin_mismatch"}, status_code=403)

    if ctx is not None and path.startswith("/api/") and not path.startswith("/api/auth/") \
            and mfa_enrollment_required(ctx):
        return JSONResponse({"detail": "mfa_enrollment_required"}, status_code=403)

    if not enforced or not path.startswith("/api/") or is_open(path):
        return None
    if ctx is not None or _bearer_ok(request) or _internal_ok(request):
        return None
    return JSONResponse({"detail": "login_required"}, status_code=401)


def tenant_bound(ctx: dict) -> bool:
    """A tenant IdP can establish identity only within its own organization."""
    return bool(ctx["session"].get("idp_id")) or ctx["session"]["auth_method"] in ("saml", "oidc")


def mfa_enrollment_required(ctx: dict) -> bool:
    """Section 6.6: an org with `mfa_required` admits only MFA-enrolled or SSO sessions."""
    org = ctx.get("org") or {}
    return bool(org.get("mfa_required")) and not mfa.satisfied_by(ctx["session"], ctx["user"])


def mfa_satisfied(who: dict) -> bool:
    """For a principal from `orgs_router.caller`: service principals pass, sessions follow section 6.6."""
    sess = who.get("session")
    if sess is None:
        return True
    return mfa.satisfied_by(sess, who.get("user") or {})


def session_ctx(request: Request) -> dict | None:
    return request.scope.get("agd_session")


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for") or ""
    if fwd and settings.agd_trust_forwarded_for:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else ""
