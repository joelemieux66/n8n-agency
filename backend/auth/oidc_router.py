"""/api/auth/oidc/{org}: start and callback for org OIDC (spec sections 5.2, 5.4, 6.2).

Purposes: `login` (new session), `test` (admin round trip from the settings
page, records `last_test_ok_at`), `stepup` (re-authenticate the current
session through the IdP). test and stepup return a small page that reports to
the opener window and closes.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from backend import audit
from backend.auth import idps, limits, middleware, mode, oidc, sessions, social, social_router, sso, store
from backend.auth.sso_web import login_fail, org_by_slug, popup, safe_next
from backend.database import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/oidc", tags=["auth"])

_safe_next = safe_next
_org = org_by_slug


def _login_fail(code: str, org: str, detail: str = "") -> RedirectResponse:
    return login_fail(code, org, detail, clear_cookie=oidc.state_cookie_name())


def _popup(purpose: str, ok: bool, error: str = "", summary: dict | None = None, detail: str = ""):
    return popup(purpose, ok, error, summary, detail, clear_cookie=oidc.state_cookie_name())


@router.get("/{org}/start")
async def start(org: str, request: Request, purpose: str = "login", next: str = "/", login_hint: str = ""):
    if mode.effective() == "edge":
        return _login_fail("auth_mode_edge", org)
    if not limits.ip_allowed(middleware.client_ip(request)):
        return _login_fail("too_many_attempts", org)
    db = await get_db()
    if social.is_social(org):
        return await _social_start(db, request, org, purpose, next)
    org_row = await _org(db, org)
    if org_row is None:
        return _login_fail("org_not_found", org)
    idp = await idps.get(db, org_row["id"])
    if idp is None or idp["kind"] != "oidc":
        return _login_fail("no_idp", org)
    ctx = middleware.session_ctx(request)
    session_id = None
    if purpose in ("test", "stepup"):
        if ctx is None or ctx["org_id"] != org_row["id"]:
            return _popup(purpose, False, "login_required")
        if purpose == "test" and (ctx.get("membership") or {}).get("org_role") not in ("owner", "admin"):
            return _popup(purpose, False, "org_role_required")
        session_id = ctx["session"]["id"]
    elif purpose != "login":
        return _login_fail("bad_purpose", org)
    if purpose != "test" and not idp.get("enabled"):
        return _login_fail("idp_disabled", org)
    try:
        url, state = await oidc.begin(
            db, idp=idp, org_slug=org, purpose=purpose, next_path=_safe_next(next),
            login_hint=login_hint[:200], session_id=session_id,
        )
    except oidc.OidcError as e:
        await db.commit()
        if purpose == "login":
            return _login_fail(e.code, org, e.detail)
        return _popup(purpose, False, e.code, detail=e.detail)
    await db.commit()
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(value=state, **oidc.state_cookie_kwargs())
    return resp


async def _social_start(db, request: Request, provider: str, purpose: str, next: str):
    """Google or Microsoft: the synthetic IdP through the same authorization-code flow."""
    err, session_id = await social_router._check_start(request, provider, purpose)
    if err is not None:
        return err
    idp = social.synthetic_idp(provider)
    try:
        url, state = await oidc.begin(db, idp=idp, org_slug=provider, purpose=purpose, next_path=_safe_next(next),
                                      session_id=session_id)
    except oidc.OidcError as e:
        await db.commit()
        if purpose == "login":
            return _login_fail(e.code, provider, e.detail)
        return _popup(purpose, False, e.code, detail=e.detail)
    await db.commit()
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(value=state, **oidc.state_cookie_kwargs())
    return resp


@router.get("/{org}/callback")
async def callback(org: str, request: Request, code: str = "", state: str = "", error: str = "",
                   error_description: str = ""):
    db = await get_db()
    cookie_state = request.cookies.get(oidc.state_cookie_name()) or ""
    ip = middleware.client_ip(request)
    if social.is_social(org) and not social.enabled(org):
        return _login_fail("provider_disabled", org)
    if error:
        # The IdP refused; the state row is left to expire.
        audit.record("auth.sso.refused", outcome="refused", org=org, reason=error, idp_error=error_description[:200])
        return _login_fail("idp_error", org, error_description or error)
    try:
        payload, claims = await oidc.finish(db, code=code, state=state, cookie_state=cookie_state)
    except oidc.OidcError as e:
        await db.commit()
        audit.record("auth.sso.refused", outcome="refused", org=org, reason=e.code, detail=e.detail, ip=ip)
        purpose = "login"
        if e.code not in ("state_mismatch", "state_invalid"):
            try:
                purpose = (await _peek_purpose(db, state)) or "login"
            except Exception:
                purpose = "login"
        if purpose == "login":
            return _login_fail(e.code, org, e.detail)
        return _popup(purpose, False, e.code, detail=e.detail)
    purpose = payload["purpose"]
    idp = payload["idp"]
    if social.is_social(org):
        if payload.get("org_slug") != org or idp["id"] != f"social:{org}":
            await db.commit()
            return _login_fail("state_invalid", org)
        who = social.who_from_oidc(org, claims)
        return await social_router.complete(db, request, provider=org, purpose=purpose, payload=payload, who=who,
                                            clear_cookie=oidc.state_cookie_name())
    org_row = await store.get_org(db, payload["org_id"])
    if org_row is None or org_row["slug"] != org:
        await db.commit()
        return _login_fail("org_not_found", org)

    if purpose == "test":
        ctx = middleware.session_ctx(request)
        if ctx is None or ctx["session"]["id"] != payload.get("session_id"):
            await db.commit()
            return _popup("test", False, "session_changed")
        who = sso.extract(idp, claims)
        rule = sso.match_rule(idp.get("group_role_map") or [], who["groups"])
        summary = {"subject": who["subject"], "email": who["email"], "name": who["name"], "groups": who["groups"],
                   "email_verified": who["email_verified"], "matched_rule": rule["group"] if rule else None,
                   "by": ctx["user"]["id"]}
        await idps.mark_test(db, idp["id"], True, summary)
        await db.commit()
        audit.record("org.idp.tested", org_id=org_row["id"], idp_id=idp["id"], by=ctx["user"]["id"], ok=True)
        return _popup("test", True, summary=summary)

    if purpose == "stepup":
        ctx = middleware.session_ctx(request)
        if ctx is None or ctx["session"]["id"] != payload.get("session_id"):
            await db.commit()
            return _popup("stepup", False, "session_changed")
        if not await sso.subject_belongs_to(db, idp, claims, ctx["user"]["id"]):
            await db.commit()
            audit.record("auth.sso.refused", outcome="refused", org=org, reason="stepup_subject_mismatch",
                         user_id=ctx["user"]["id"])
            return _popup("stepup", False, "subject_mismatch", detail="The IdP asserted a different user.")
        await sessions.refresh_assurance(db, ctx["session"]["id"], "sso")
        await db.commit()
        audit.record("auth.sso.login", user_id=ctx["user"]["id"], org_id=org_row["id"], idp_id=idp["id"],
                     purpose="stepup")
        return _popup("stepup", True)

    # login
    if not idp.get("enabled"):
        await db.commit()
        return _login_fail("idp_disabled", org)
    try:
        result = await sso.resolve_login(db, org_row, idp, claims)
    except sso.SsoRefused as e:
        await db.commit()
        audit.record("auth.sso.refused", outcome="refused", org_id=org_row["id"], idp_id=idp["id"], reason=e.code,
                     email=e.detail, ip=ip)
        return _login_fail(e.code, org, e.detail if e.code == "sso_not_provisioned" else "")
    user = result["user"]
    raw, _ = await sessions.create(
        db, user_id=user["id"], org_id=org_row["id"], auth_method="oidc", assurance="sso", idp_id=idp["id"],
        ip=ip, user_agent=request.headers.get("user-agent", ""), org=org_row,
    )
    await db.commit()
    audit.record("auth.sso.login", user_id=user["id"], org_id=org_row["id"], idp_id=idp["id"],
                 email=result["who"]["email"], created=result["created"],
                 rule=result["rule"]["group"] if result["rule"] else None, ip=ip)
    resp = RedirectResponse(_safe_next(payload.get("next")), status_code=303)
    _, max_sec = sessions.lifetimes("oidc", org_row)
    resp.set_cookie(value=raw, **sessions.cookie_kwargs(max_sec))
    resp.delete_cookie(oidc.state_cookie_name(), path="/")
    return resp


async def _peek_purpose(db, state: str) -> str | None:
    """The purpose of an already-consumed state row (for choosing popup vs redirect on failure)."""
    import hashlib

    rows = await db.fetch(
        "SELECT payload_json FROM auth_tokens WHERE token_hash = ? AND kind = 'oidc_state'",
        (hashlib.sha256(state.encode()).hexdigest(),),
    )
    if not rows:
        return None
    return json.loads(rows[0]["payload_json"] or "{}").get("purpose")
