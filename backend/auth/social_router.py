"""Social sign-in routes and the completion shared with the OIDC router (spec section 6.7).

GitHub: `/api/auth/oauth/github/start|callback`. Google and Microsoft reuse
`/api/auth/oidc/{provider}/start|callback` (oidc_router hands social slugs
here). Purposes: `login` (session), `link` (attach to the signed-in account,
popup), `stepup` (re-authenticate the session, popup).
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from backend import audit
from backend.auth import emails, limits, mfa, middleware, mode, oidc, orgs, sessions, social, sso, store
from backend.auth.sso_web import login_fail, popup, safe_next
from backend.database import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/oauth", tags=["auth"])


def _fail(code: str, provider: str, detail: str = "", cookie: str | None = None) -> RedirectResponse:
    return login_fail(code, provider, detail, clear_cookie=cookie)


async def complete(
    db, request: Request, *, provider: str, purpose: str, payload: dict[str, Any], who: dict[str, Any],
    clear_cookie: str,
) -> Response:
    """Turn a provider's verified person into a session, a link or a step-up."""
    ip = middleware.client_ip(request)
    if purpose in ("link", "stepup"):
        ctx = middleware.session_ctx(request)
        if ctx is None or ctx["session"]["id"] != payload.get("session_id"):
            await db.commit()
            return popup(purpose, False, "session_changed", clear_cookie=clear_cookie)
        if middleware.tenant_bound(ctx):
            return popup(purpose, False, "account_signin_required", clear_cookie=clear_cookie)
        try:
            if purpose == "link":
                await social.link(db, provider, who, ctx["user"]["id"])
            elif not await social.belongs_to(db, provider, who, ctx["user"]["id"]):
                raise social.SocialError("subject_mismatch", "The provider asserted a different account.")
        except social.SocialError as e:
            await db.commit()
            return popup(purpose, False, e.code, detail=e.detail, clear_cookie=clear_cookie)
        if purpose == "link":
            audit.record("auth.identity.linked", user_id=ctx["user"]["id"], provider=provider)
            primary = next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), "")
            if primary:
                label = social.PROVIDERS[provider]["label"]
                subj, text = emails.t_security(f"{label} sign-in was linked to your account.")
                await emails.send(primary, subj, text)
        else:
            await sessions.refresh_assurance(db, ctx["session"]["id"], ctx["session"]["assurance"])
        await db.commit()
        return popup(purpose, True, summary={"provider": provider, "email": who["email"]}, clear_cookie=clear_cookie)

    try:
        result = await social.resolve(db, provider, who)
    except social.SocialError as e:
        await db.commit()
        audit.record("auth.social.refused", outcome="refused", provider=provider, reason=e.code, email=e.detail, ip=ip)
        return _fail(e.code, provider, "", clear_cookie)
    user = result["user"]
    org_id = await orgs.landing_org(db, user)
    org_row = await store.get_org(db, org_id) if org_id else None
    membership = await store.membership(db, org_id, user["id"]) if org_id else None
    if org_row is None or membership is None:
        await db.commit()
        return _fail("no_membership", provider, "", clear_cookie)
    block = await sso.password_blocked(db, org_row, membership["org_role"], await store.emails_of(db, user["id"]))
    if block:
        await db.commit()
        audit.record("auth.sso.refused", outcome="refused", user_id=user["id"], reason="sso_required", ip=ip,
                     provider=provider)
        return _fail("sso_required", block["org"], "", clear_cookie)
    if result["linked"]:
        audit.record("auth.identity.linked", user_id=user["id"], provider=provider, via="login")
        subj, text = emails.t_security(
            f"{social.PROVIDERS[provider]['label']} sign-in was linked to your account by signing in with it."
        )
        await emails.send(who["email"], subj, text)
    next_path = safe_next(payload.get("next"))
    if user.get("mfa_enabled"):
        # The account's own second factor still applies (section 6.6); the login page finishes it.
        challenge = await sessions.issue_token(
            db, "mfa_challenge", user["id"], mfa.CHALLENGE_TTL,
            {"email": who["email"], "ip": ip, "org_id": org_id, "method": provider, "next": next_path},
        )
        await db.commit()
        audit.record("auth.login.mfa_challenge", user_id=user["id"], ip=ip, method=provider)
        resp = RedirectResponse(f"/login?mfa={challenge}", status_code=303)
        resp.delete_cookie(clear_cookie, path="/")
        return resp
    await orgs.remember(db, user["id"], org_id)
    raw, _ = await sessions.create(
        db, user_id=user["id"], org_id=org_id, auth_method=provider, assurance="password", ip=ip,
        user_agent=request.headers.get("user-agent", ""), org=org_row,
    )
    await db.commit()
    audit.record("auth.login.ok", user_id=user["id"], email=who["email"], ip=ip, method=provider,
                 created=result["created"], org_id=org_id)
    if result["created"]:
        audit.record("auth.signup", user_id=user["id"], email=who["email"], via=provider)
    resp = RedirectResponse(next_path, status_code=303)
    _, max_sec = sessions.lifetimes(provider, org_row)
    resp.set_cookie(value=raw, **sessions.cookie_kwargs(max_sec))
    resp.delete_cookie(clear_cookie, path="/")
    return resp


def _popup_purpose(purpose: str) -> bool:
    return purpose in ("link", "stepup")


async def _check_start(request: Request, provider: str, purpose: str) -> tuple[Response | None, str | None]:
    """Common start checks. Returns (error response, session id for popup purposes)."""
    if not social.enabled(provider):
        return _fail("provider_disabled", provider), None
    if not limits.ip_allowed(middleware.client_ip(request)):
        return _fail("too_many_attempts", provider), None
    if purpose not in social.PURPOSES:
        return _fail("bad_purpose", provider), None
    if _popup_purpose(purpose):
        ctx = middleware.session_ctx(request)
        if ctx is None:
            return popup(purpose, False, "login_required"), None
        if middleware.tenant_bound(ctx):
            return popup(purpose, False, "account_signin_required"), None
        return None, ctx["session"]["id"]
    return None, None


@router.get("/github/start")
async def github_start(request: Request, purpose: str = "login", next: str = "/"):
    err, session_id = await _check_start(request, "github", purpose)
    if err is not None:
        return err
    db = await get_db()
    try:
        url, state = await social.github_begin(db, purpose=purpose, next_path=safe_next(next), session_id=session_id)
    except social.SocialError as e:
        await db.commit()
        return popup(purpose, False, e.code) if _popup_purpose(purpose) else _fail(e.code, "github", e.detail)
    await db.commit()
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(value=state, **oidc.state_cookie_kwargs())
    return resp


@router.get("/github/callback")
async def github_callback(request: Request, code: str = "", state: str = "", error: str = "",
                          error_description: str = ""):
    db = await get_db()
    cookie = oidc.state_cookie_name()
    if not social.enabled("github"):
        return _fail("provider_disabled", "github", "", cookie)
    if error:
        audit.record("auth.social.refused", outcome="refused", provider="github", reason=error)
        return _fail("idp_error", "github", error_description or error, cookie)
    try:
        payload, who = await social.github_finish(db, code=code, state=state,
                                                  cookie_state=request.cookies.get(cookie) or "")
    except social.SocialError as e:
        await db.commit()
        audit.record("auth.social.refused", outcome="refused", provider="github", reason=e.code, detail=e.detail)
        return _fail(e.code, "github", e.detail, cookie)
    return await complete(db, request, provider="github", purpose=payload.get("purpose", "login"), payload=payload,
                          who=who, clear_cookie=cookie)


def cloud_only() -> bool:
    return mode.is_cloud()
