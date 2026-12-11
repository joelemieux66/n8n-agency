"""/api/auth: state, setup, signup, login, logout, me, org switch, sessions, password, email (spec section 10).

Public routes answer the same shape for known and unknown addresses so the
endpoint does not enumerate accounts. Interactive success sets the session
cookie; `fresh` routes need an authentication within the last 15 minutes.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from backend import audit, roles
from backend.auth import (
    access,
    api_keys,
    emails,
    idps,
    limits,
    mfa,
    middleware,
    mode,
    oidc,
    orgs,
    passwords,
    saml,
    sessions,
    social,
    sso,
    store,
)
from backend.auth.sessions import now_str
from backend.database import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

VERIFY_TTL = 3600
RESET_TTL = 3600
EMAIL_CHANGE_TTL = 3600
EMAIL_CANCEL_TTL = 24 * 3600


# ── dependencies ──────────────────────────────────────────────────────────────


def ctx_or_401(request: Request) -> dict:
    ctx = middleware.session_ctx(request)
    if ctx is None:
        # Edge mode has no accounts, so there is no login to send the browser to.
        if mode.effective() == "edge":
            raise HTTPException(status_code=409, detail="auth_mode_edge")
        raise HTTPException(status_code=401, detail="login_required")
    return ctx


def account_session(request: Request) -> dict:
    ctx = ctx_or_401(request)
    if middleware.tenant_bound(ctx):
        raise HTTPException(status_code=403, detail="account_signin_required")
    return ctx


def fresh_or_403(request: Request) -> dict:
    ctx = account_session(request)
    if not sessions.is_fresh(ctx["session"]):
        raise HTTPException(status_code=403, detail={"detail": "step_up_required", "need": "fresh"})
    return ctx


def _attempt_key(ctx: dict) -> str:
    """Failures on signed-in routes are counted apart from sign-in, so neither locks the other."""
    return f"step-up:{ctx['user']['id']}"


async def _step_up_open(db, ctx: dict) -> None:
    """429 while failed password or code attempts on signed-in routes hold the lock."""
    if await limits.locked_until(db, _attempt_key(ctx)):
        raise HTTPException(status_code=429, detail="too_many_attempts")


async def _step_up_failed(db, ctx: dict, request: Request, detail: str, step: str) -> HTTPException:
    """Count a wrong password or code on a signed-in route. The failure that locks the account ends the session."""
    key, ip = _attempt_key(ctx), middleware.client_ip(request)
    await limits.record(db, key, ip, False)
    locked = bool(await limits.locked_until(db, key))
    if locked:
        await sessions.revoke(db, ctx["session"]["id"], "step_up_failures")
    await db.commit()
    audit.record("auth.step_up.fail", outcome="refused", user_id=ctx["user"]["id"], ip=ip, step=step, locked=locked)
    return HTTPException(status_code=401, detail=detail)


def _set_cookie(response: Response, raw: str, auth_method: str, org: dict | None = None) -> None:
    _, max_sec = sessions.lifetimes(auth_method, org)
    response.set_cookie(value=raw, **sessions.cookie_kwargs(max_sec))


def _clear_cookie(response: Response) -> None:
    kw = sessions.cookie_kwargs(0)
    response.delete_cookie(key=kw["key"], path="/", secure=kw["secure"], httponly=True, samesite="lax")
    sessions.clear_instance_cookie(response)


def _user_view(ctx: dict, request: Request) -> dict:
    user, m = ctx["user"], ctx.get("membership") or {}
    primary = next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), None)
    return {
        "user_id": user["id"],
        "display_name": user["display_name"],
        "email": primary,
        "org_id": ctx["org_id"],
        "org_role": m.get("org_role"),
        "workspace_roles": m.get("workspace_roles", {}),
        "role": access.workspace_role(ctx, access.requested_workspace(request)),
        "mfa_enabled": bool(user.get("mfa_enabled")),
        "auth_method": ctx["session"]["auth_method"],
    }


async def needs_setup(db) -> bool:
    """No user can authenticate yet: no identity row of any kind."""
    rows = await db.fetch("SELECT 1 FROM identities LIMIT 1")
    return not rows


# ── state and setup ───────────────────────────────────────────────────────────


@router.get("/state")
async def state(request: Request):
    db = await get_db()
    ctx = middleware.session_ctx(request)
    m = mode.effective()
    out = {
        "mode": m,
        "needs_setup": (await needs_setup(db)) if m == "local" else False,
        "authenticated": ctx is not None,
        "user": _user_view(ctx, request) if ctx else None,
        "email_provider": emails.provider(),
        # open_edge, install_admin and, on an open install, admin_token_configured. Booleans only.
        **roles.admin_access(request),
    }
    if m == "cloud":
        out["signup"] = True
        out["social"] = social.configured()
    return out


class SetupBody(BaseModel):
    email: str
    password: str
    display_name: str = ""
    org_name: str = ""


@router.post("/setup")
async def setup(body: SetupBody, request: Request, response: Response):
    """First owner (local). Only while no identity exists; the typed address counts as verified."""
    if mode.effective() == "edge":
        raise HTTPException(status_code=409, detail="auth_mode_edge")
    if mode.is_cloud():
        raise HTTPException(status_code=409, detail="use_signup")
    db = await get_db()
    if not await needs_setup(db):
        raise HTTPException(status_code=409, detail="setup_done")
    try:
        email = store.normalize_email(body.email)
    except store.InvalidEmail:
        raise HTTPException(status_code=400, detail="invalid_email")
    try:
        await passwords.validate_new_password(body.password, email.split("@", 1)[0], body.org_name)
    except passwords.WeakPassword as e:
        raise HTTPException(status_code=400, detail={"detail": "weak_password", "reason": e.reason, "hint": e.detail})
    await store.ensure_org(db, store.DEFAULT_ORG, body.org_name.strip() or "Default")
    if body.org_name.strip():
        await db.execute("UPDATE orgs SET name = ? WHERE id = ?", (body.org_name.strip(), store.DEFAULT_ORG))
    existing = await store.user_by_email(db, email)
    uid = existing["id"] if existing else await store.create_user(
        db, display_name=body.display_name.strip() or email.split("@", 1)[0], email=email, verified=True
    )
    if existing and body.display_name.strip():
        await db.execute("UPDATE users SET display_name = ? WHERE id = ?", (body.display_name.strip(), uid))
    await db.execute(
        "UPDATE user_emails SET verified_at = COALESCE(verified_at, ?) WHERE email = ?", (now_str(), email)
    )
    await store.set_password_identity(db, uid, passwords.hash_password(body.password))
    await store.ensure_membership(db, store.DEFAULT_ORG, uid, "owner", {"*": "admin"})
    await db.execute(
        "UPDATE memberships SET org_role = 'owner', workspace_roles_json = '{\"*\": \"admin\"}' "
        "WHERE org_id = ? AND user_id = ?",
        (store.DEFAULT_ORG, uid),
    )
    raw, _ = await sessions.create(
        db, user_id=uid, org_id=store.DEFAULT_ORG, auth_method="password", assurance="password",
        ip=middleware.client_ip(request), user_agent=request.headers.get("user-agent", ""),
    )
    await db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_str(), uid))
    await db.commit()
    _set_cookie(response, raw, "password")
    audit.record("auth.setup", user_id=uid, email=email)
    return {"ok": True, "user_id": uid}


# ── signup (cloud) ────────────────────────────────────────────────────────────


class SignupBody(BaseModel):
    email: str


@router.post("/signup", status_code=202)
async def signup(body: SignupBody, request: Request):
    """Send a mailbox enrollment link. Password selection follows mailbox proof."""
    if not mode.is_cloud():
        raise HTTPException(status_code=409, detail="signup_disabled")
    ip = middleware.client_ip(request)
    if not limits.ip_allowed(ip):
        raise HTTPException(status_code=429, detail="too_many_attempts")
    db = await get_db()
    try:
        email = store.normalize_email(body.email)
    except store.InvalidEmail:
        raise HTTPException(status_code=400, detail="invalid_email")
    async with db.transaction() as tx:
        await tx.fetch("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (email,))
        existing = await store.user_by_email(tx, email)
        if existing is None:
            uid = await store.create_user(tx, display_name=email.split("@", 1)[0], email=email,
                                          verified=False, status="pending_verification")
        else:
            uid = existing["id"]
    if existing is None or existing["status"] == "pending_verification":
        await _send_signup_link(db, uid, email)
        audit.record("auth.signup", user_id=uid, email=email, ip=ip)
    else:
        subj, text = emails.t_signup_exists(emails.link("/login?forgot=1"))
        await emails.send(email, subj, text)
        audit.record("auth.signup", outcome="refused", email=email, reason="exists", ip=ip)
    return {"ok": True, "link": None}


async def _send_signup_link(db, uid: str, email: str) -> None:
    await sessions.void_tokens(db, "signup", uid)
    raw = await sessions.issue_token(db, "signup", uid, VERIFY_TTL, {"email": email})
    subj, text = emails.t_verify(emails.link(f"/login#enroll={raw}"))
    await emails.send(email, subj, text)


class SignupComplete(BaseModel):
    token: str
    password: str
    display_name: str = ""


@router.post("/signup/complete")
async def complete_signup(body: SignupComplete):
    if not mode.is_cloud():
        raise HTTPException(status_code=409, detail="signup_disabled")
    db = await get_db()
    token = await sessions.peek_token(db, "signup", body.token)
    if not token:
        raise HTTPException(status_code=400, detail="invalid_token")
    email = token["payload"]["email"]
    name = body.display_name.strip()[:120] or email.split("@", 1)[0]
    try:
        await passwords.validate_new_password(body.password, email.split("@", 1)[0], name)
    except passwords.WeakPassword as e:
        raise HTTPException(status_code=400, detail={"detail": "weak_password", "reason": e.reason, "hint": e.detail})
    password_hash = passwords.hash_password(body.password)
    async with db.transaction() as tx:
        proof = await sessions.consume_token(tx, "signup", body.token)
        if not proof:
            raise HTTPException(status_code=400, detail="invalid_token")
        uid = proof["user_id"]
        activated = await tx.fetch(
            "UPDATE users SET status = 'active', display_name = ? WHERE id = ? "
            "AND status = 'pending_verification' RETURNING id", (name, uid),
        )
        if not activated:
            raise HTTPException(status_code=400, detail="invalid_token")
        # Replace any pre-upgrade pending password that was submitted before verification.
        await tx.execute("DELETE FROM identities WHERE user_id = ? AND provider = 'password'", (uid,))
        await store.set_password_identity(tx, uid, password_hash)
        verified = await tx.fetch(
            "UPDATE user_emails SET verified_at = ? WHERE user_id = ? AND email = ? AND kind = 'primary' "
            "RETURNING email", (now_str(), uid, email),
        )
        if not verified:
            raise HTTPException(status_code=400, detail="invalid_token")
        await sessions.void_tokens(tx, "signup", uid)
    audit.record("auth.email.verified", user_id=uid, email=email)
    return {"ok": True}


class ResendBody(BaseModel):
    email: str


@router.post("/signup/resend", status_code=202)
async def signup_resend(body: ResendBody, request: Request):
    """A fresh verification link for a pending signup; silent for anything else."""
    if not mode.is_cloud():
        raise HTTPException(status_code=409, detail="signup_disabled")
    if not limits.ip_allowed(middleware.client_ip(request)):
        raise HTTPException(status_code=429, detail="too_many_attempts")
    db = await get_db()
    try:
        email = store.normalize_email(body.email)
    except store.InvalidEmail:
        return {"ok": True}
    user = await store.user_by_email(db, email)
    if user and user.get("status") == "pending_verification":
        await _send_signup_link(db, user["id"], email)
        await db.commit()
    return {"ok": True, "link": None}


# ── login ─────────────────────────────────────────────────────────────────────


class LookupBody(BaseModel):
    email: str


@router.post("/lookup")
async def lookup(body: LookupBody, request: Request):
    """Routing for the login page (section 5.2): password, or sso when the domain's org requires it."""
    if mode.effective() == "edge":
        return {"method": "edge"}
    if not limits.ip_allowed(middleware.client_ip(request)):
        raise HTTPException(status_code=429, detail="too_many_attempts")
    try:
        email = store.normalize_email(body.email)
    except store.InvalidEmail:
        return {"method": "password"}
    db = await get_db()
    return await sso.routing(db, email)


class LoginBody(BaseModel):
    email: str
    password: str


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response):
    if mode.effective() == "edge":
        raise HTTPException(status_code=409, detail="auth_mode_edge")
    ip = middleware.client_ip(request)
    if not limits.ip_allowed(ip):
        raise HTTPException(status_code=429, detail="too_many_attempts")
    db = await get_db()
    try:
        email = store.normalize_email(body.email)
    except store.InvalidEmail:
        raise HTTPException(status_code=401, detail="invalid_credentials")
    if await limits.locked_until(db, email):
        audit.record("auth.login.locked", outcome="refused", email=email, ip=ip)
        raise HTTPException(status_code=401, detail="invalid_credentials")
    user = await store.user_by_email(db, email)
    stored = await store.password_hash_of(db, user["id"]) if user else None
    ok, rehash = passwords.verify_password(stored or "", body.password)
    if not ok or user is None or user.get("status") == "disabled":
        # Burn comparable time for an unknown address so the two cases look alike.
        if stored is None:
            passwords.verify_password(passwords.hash_password("x" * 12), "y" * 12)
        await limits.record(db, email, ip, False)
        await db.commit()
        audit.record("auth.login.fail", outcome="refused", email=email, ip=ip)
        raise HTTPException(status_code=401, detail="invalid_credentials")
    if user.get("status") != "active":
        # Right password, unconfirmed address: say so (the password already proved the caller).
        await db.commit()
        raise HTTPException(status_code=403, detail="verify_email")
    org_id = await orgs.landing_org(db, user)
    membership = await store.membership(db, org_id, user["id"]) if org_id else None
    if membership is None:
        await limits.record(db, email, ip, False)
        await db.commit()
        raise HTTPException(status_code=403, detail="no_membership")
    org_row = await store.get_org(db, org_id)
    block = await sso.password_blocked(db, org_row, membership["org_role"], await store.emails_of(db, user["id"]))
    if block:
        await db.commit()
        audit.record("auth.sso.refused", outcome="refused", email=email, reason="sso_required", ip=ip)
        raise HTTPException(status_code=403, detail={"detail": "sso_required", **block})
    if rehash:
        await db.execute(
            "UPDATE identities SET password_hash = ?, last_used_at = ? WHERE user_id = ? AND provider = 'password'",
            (passwords.hash_password(body.password), now_str(), user["id"]),
        )
    else:
        await db.execute(
            "UPDATE identities SET last_used_at = ? WHERE user_id = ? AND provider = 'password'",
            (now_str(), user["id"]),
        )
    await limits.record(db, email, ip, True)
    if user.get("mfa_enabled"):
        # Second factor: a short-lived challenge the browser completes at /mfa/verify (section 6.6).
        challenge = await sessions.issue_token(
            db, "mfa_challenge", user["id"], mfa.CHALLENGE_TTL,
            {"email": email, "ip": ip, "org_id": org_id, "rehash": rehash},
        )
        await db.commit()
        audit.record("auth.login.mfa_challenge", user_id=user["id"], email=email, ip=ip)
        return {"ok": False, "mfa_required": True, "challenge": challenge}
    await orgs.remember(db, user["id"], org_id)
    raw, _ = await sessions.create(
        db, user_id=user["id"], org_id=org_id, auth_method="password", assurance="password",
        ip=ip, user_agent=request.headers.get("user-agent", ""), org=org_row,
    )
    await db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_str(), user["id"]))
    await db.commit()
    _set_cookie(response, raw, "password", org_row)
    audit.record("auth.login.ok", user_id=user["id"], email=email, ip=ip, rehashed=rehash)
    return {"ok": True, "user_id": user["id"]}


class MfaVerifyBody(BaseModel):
    challenge: str
    code: str


@router.post("/mfa/verify")
async def mfa_verify(body: MfaVerifyBody, request: Request, response: Response):
    """Second step of a password login: TOTP or recovery code against a live challenge."""
    ip = middleware.client_ip(request)
    if not limits.ip_allowed(ip):
        raise HTTPException(status_code=429, detail="too_many_attempts")
    db = await get_db()
    tok = await sessions.peek_token(db, "mfa_challenge", body.challenge)
    if tok is None:
        raise HTTPException(status_code=401, detail="challenge_expired")
    email = tok["payload"].get("email", "")
    user = await store.get_user(db, tok["user_id"])
    if user is None or user.get("status") != "active" or await limits.locked_until(db, email):
        raise HTTPException(status_code=401, detail="invalid_code")
    try:
        how = await mfa.check(db, user, body.code)
    except mfa.InvalidCode:
        await limits.record(db, email, ip, False)
        await db.commit()
        audit.record("auth.login.fail", outcome="refused", user_id=user["id"], email=email, ip=ip, step="mfa")
        raise HTTPException(status_code=401, detail="invalid_code")
    await sessions.consume_token(db, "mfa_challenge", body.challenge)
    await limits.record(db, email, ip, True)
    org_row = await store.get_org(db, tok["payload"].get("org_id") or store.DEFAULT_ORG)
    method = tok["payload"].get("method") or "password"
    org_id = org_row["id"] if org_row else store.DEFAULT_ORG
    await orgs.remember(db, user["id"], org_id)
    raw, _ = await sessions.create(
        db, user_id=user["id"], org_id=org_id, auth_method=method,
        assurance="mfa", ip=ip, user_agent=request.headers.get("user-agent", ""), org=org_row,
    )
    await db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_str(), user["id"]))
    await db.commit()
    _set_cookie(response, raw, method, org_row)
    audit.record("auth.login.ok", user_id=user["id"], email=email, ip=ip, mfa=how, method=method)
    if how == "recovery":
        left = await mfa.recovery_left(db, user["id"])
        audit.record("auth.mfa.recovery_used", user_id=user["id"], left=left)
        if email:
            subj, text = emails.t_security(f"A recovery code was used to sign in. {left} remain.")
            await emails.send(email, subj, text)
    return {"ok": True, "user_id": user["id"], "method": how, "next": tok["payload"].get("next") or "/"}


@router.post("/logout")
async def logout(request: Request, response: Response):
    """Revoke and clear. `redirect` carries the IdP's end-session URL when RP logout is on (section 5.6)."""
    ctx = middleware.session_ctx(request)
    redirect = None
    if ctx:
        db = await get_db()
        await sessions.revoke(db, ctx["session"]["id"], "logout")
        sess = ctx["session"]
        if sess["auth_method"] in ("oidc", "saml") and sess.get("idp_id"):
            idp = await idps.get_by_id(db, sess["idp_id"])
            org_row = await store.get_org(db, sess.get("active_org_id") or "")
            if idp and idp["kind"] == "oidc":
                redirect = await oidc.logout_url(idp, emails.link("/login?signed_out=1"))
            elif idp and org_row:
                redirect = await saml.logout_url(db, idp, org_row["slug"], sess, "/login?signed_out=1")
        await db.commit()
        audit.record("auth.logout", user_id=ctx["user"]["id"], rp_logout=bool(redirect))
    _clear_cookie(response)
    return {"ok": True, "redirect": redirect}


class ReauthBody(BaseModel):
    password: str
    code: str = ""


@router.post("/reauth")
async def reauth(body: ReauthBody, request: Request, ctx: dict = Depends(ctx_or_401)):
    """Step-up: re-enter the password to restart the fresh window."""
    db = await get_db()
    stored = await store.password_hash_of(db, ctx["user"]["id"])
    if stored is None:
        method = ctx["session"]["auth_method"]
        if method in social.METHODS:
            raise HTTPException(status_code=400,
                                detail={"detail": "no_password", "sso": social.start_path(method, "stepup")})
        org = await store.get_org(db, ctx["org_id"])
        slug = org["slug"] if org else ctx["org_id"]
        idp = await idps.get(db, ctx["org_id"])
        start = idps.start_path(idp, slug, "stepup") if idp else f"/api/auth/oidc/{slug}/start?purpose=stepup"
        raise HTTPException(status_code=400, detail={"detail": "no_password", "sso": start})
    await _step_up_open(db, ctx)
    ok, _ = passwords.verify_password(stored, body.password)
    if not ok:
        raise await _step_up_failed(db, ctx, request, "invalid_credentials", "reauth")
    assurance = ctx["session"]["assurance"]
    if ctx["user"].get("mfa_enabled"):
        if not body.code.strip():
            raise HTTPException(status_code=400, detail="mfa_code_required")
        try:
            await mfa.check(db, ctx["user"], body.code)
        except mfa.InvalidCode:
            raise await _step_up_failed(db, ctx, request, "invalid_code", "reauth_mfa")
        assurance = "mfa"
    await limits.record(db, _attempt_key(ctx), middleware.client_ip(request), True)
    await sessions.refresh_assurance(db, ctx["session"]["id"], assurance)
    await db.commit()
    return {"ok": True}


# ── mfa (section 6.6) ─────────────────────────────────────────────────────────


class MfaCodeBody(BaseModel):
    code: str = ""


@router.post("/mfa/enroll")
async def mfa_enroll(ctx: dict = Depends(fresh_or_403)):
    """A new pending secret: QR and text for the authenticator; nothing is on until `confirm`."""
    db = await get_db()
    if ctx["user"].get("mfa_enabled"):
        raise HTTPException(status_code=409, detail="mfa_already_enabled")
    secret = await mfa.start_enrollment(db, ctx["user"]["id"])
    await db.commit()
    primary = next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), ctx["user"]["id"])
    uri = mfa.otpauth_uri(secret, primary)
    return {"secret": secret, "otpauth_uri": uri, "qr_svg": mfa.qr_svg(uri)}


@router.post("/mfa/confirm")
async def mfa_confirm(body: MfaCodeBody, ctx: dict = Depends(fresh_or_403)):
    """A valid code turns the pending secret on, issues recovery codes and signs out other sessions."""
    db = await get_db()
    user = await store.get_user(db, ctx["user"]["id"])
    if user.get("mfa_enabled"):
        raise HTTPException(status_code=409, detail="mfa_already_enabled")
    secret = mfa.secret_of(user)
    if not secret:
        raise HTTPException(status_code=409, detail="mfa_not_pending")
    if not mfa.code_ok(secret, body.code):
        raise HTTPException(status_code=400, detail="invalid_code")
    codes = await mfa.enable(db, user["id"])
    revoked = await sessions.revoke_user(db, user["id"], reason="mfa_enrolled", keep=ctx["session"]["id"])
    await sessions.refresh_assurance(db, ctx["session"]["id"], "mfa")
    await db.commit()
    audit.record("auth.mfa.enrolled", user_id=user["id"], sessions_revoked=revoked)
    primary = next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), "")
    if primary:
        subj, text = emails.t_security("Two-factor authentication was turned on for your account.")
        await emails.send(primary, subj, text)
    return {"ok": True, "recovery_codes": codes, "sessions_revoked": revoked}


@router.post("/mfa/disable")
async def mfa_disable(body: MfaCodeBody, request: Request, ctx: dict = Depends(fresh_or_403)):
    """Fresh session plus a TOTP or recovery code."""
    db = await get_db()
    user = await store.get_user(db, ctx["user"]["id"])
    if not user.get("mfa_enabled"):
        raise HTTPException(status_code=409, detail="mfa_not_enabled")
    await _step_up_open(db, ctx)
    try:
        await mfa.check(db, user, body.code)
    except mfa.InvalidCode:
        raise await _step_up_failed(db, ctx, request, "invalid_code", "mfa_disable")
    await mfa.disable(db, user["id"])
    await sessions.refresh_assurance(db, ctx["session"]["id"], "password")
    await db.commit()
    audit.record("auth.mfa.disabled", user_id=user["id"])
    primary = next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), "")
    if primary:
        subj, text = emails.t_security("Two-factor authentication was turned off for your account.")
        await emails.send(primary, subj, text)
    return {"ok": True}


@router.post("/mfa/recovery/regenerate")
async def mfa_regenerate(body: MfaCodeBody, request: Request, ctx: dict = Depends(fresh_or_403)):
    db = await get_db()
    user = await store.get_user(db, ctx["user"]["id"])
    if not user.get("mfa_enabled"):
        raise HTTPException(status_code=409, detail="mfa_not_enabled")
    await _step_up_open(db, ctx)
    try:
        await mfa.check(db, user, body.code)
    except mfa.InvalidCode:
        raise await _step_up_failed(db, ctx, request, "invalid_code", "mfa_recovery")
    codes = await mfa.regenerate_recovery(db, user["id"])
    await db.commit()
    audit.record("auth.mfa.recovery_regenerated", user_id=user["id"])
    return {"ok": True, "recovery_codes": codes}


# ── me and sessions ───────────────────────────────────────────────────────────


@router.get("/me")
async def me(request: Request, ctx: dict = Depends(ctx_or_401)):
    db = await get_db()
    tenant_session = middleware.tenant_bound(ctx)
    return {
        **_user_view(ctx, request),
        "emails": [e for e in ctx["emails"] if e["kind"] == "primary"] if tenant_session else ctx["emails"],
        "identities": [] if tenant_session else await store.identities_of(db, ctx["user"]["id"]),
        "memberships": [{**ctx["membership"], "org_name": ctx["org"]["name"], "org_slug": ctx["org"]["slug"]}]
        if tenant_session else await store.memberships_of(db, ctx["user"]["id"]),
        "auth_method": ctx["session"]["auth_method"],
        "idp_id": ctx["session"].get("idp_id"),
        "assurance": ctx["session"]["assurance"],
        "fresh": sessions.is_fresh(ctx["session"]),
        "mfa_enabled": bool(ctx["user"].get("mfa_enabled")),
        "recovery_codes_left": await mfa.recovery_left(db, ctx["user"]["id"]),
        "mfa_enrollment_required": middleware.mfa_enrollment_required(ctx),
        "session_id": ctx["session"]["id"][:12],
        "org": orgs.public_view(ctx["org"]) if ctx.get("org") else None,
        "cloud": mode.is_cloud(),
        "social_providers": social.configured(),
    }


class SwitchOrgBody(BaseModel):
    org_id: str


@router.post("/org")
async def switch_org(body: SwitchOrgBody, request: Request, response: Response, ctx: dict = Depends(ctx_or_401)):
    """Change the session's active org (section 6.3). Refused when the target requires its own SSO."""
    db = await get_db()
    uid = ctx["user"]["id"]
    m = await store.membership(db, body.org_id, uid)
    org = await store.get_org(db, body.org_id)
    if m is None or org is None or org.get("deleted_at"):
        raise HTTPException(status_code=404, detail="org_not_found")
    sess = ctx["session"]
    if sess.get("idp_id") and ctx["org_id"] != org["id"]:
        raise HTTPException(status_code=403, detail="org_signin_required")
    if sess["auth_method"] in middleware.PASSWORD_CLASS or sess.get("idp_id"):
        block = await sso.password_blocked(db, org, m["org_role"], ctx["emails"])
        if block and sess.get("idp_id") != (await idps.enabled_for(db, org["id"]) or {}).get("id"):
            raise HTTPException(status_code=403, detail={"detail": "step_up_required", "need": "sso", **block})
    await sessions.set_active_org(db, sess["id"], org["id"])
    await orgs.remember(db, uid, org["id"])
    await db.commit()
    audit.record("auth.org.switched", user_id=uid, org_id=org["id"])
    # The selected instance belongs to the org the session just left.
    sessions.clear_instance_cookie(response)
    return {"ok": True, "org": orgs.public_view(org), "org_role": m["org_role"]}


@router.delete("/identities/{provider}")
async def remove_identity(provider: str, ctx: dict = Depends(fresh_or_403)):
    """Unlink a social or SSO identity. The account must keep one way to sign in."""
    db = await get_db()
    uid = ctx["user"]["id"]
    if provider == "password":
        raise HTTPException(status_code=400, detail="use_password_change")
    rows = await store.identities_of(db, uid)
    if not any(r["provider"] == provider for r in rows):
        raise HTTPException(status_code=404, detail="identity_not_found")
    if len(rows) <= 1:
        raise HTTPException(status_code=409, detail="last_identity")
    await store.remove_identity(db, uid, provider)
    await db.commit()
    audit.record("auth.identity.removed", user_id=uid, provider=provider)
    primary = next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), "")
    if primary:
        subj, text = emails.t_security(f"The {provider} sign-in method was removed from your account.")
        await emails.send(primary, subj, text)
    return {"ok": True}


class ProfileBody(BaseModel):
    display_name: str


@router.patch("/me")
async def update_me(body: ProfileBody, ctx: dict = Depends(account_session)):
    name = body.display_name.strip()
    if not name or len(name) > 120:
        raise HTTPException(status_code=400, detail="invalid_display_name")
    db = await get_db()
    await db.execute("UPDATE users SET display_name = ? WHERE id = ?", (name, ctx["user"]["id"]))
    await db.commit()
    return {"ok": True}


@router.get("/sessions")
async def list_sessions(ctx: dict = Depends(account_session)):
    db = await get_db()
    rows = await sessions.list_user(db, ctx["user"]["id"])
    current = ctx["session"]["id"]
    return {"sessions": [{**r, "id": r["id"][:12], "current": r["id"] == current} for r in rows]}


@router.delete("/sessions/{session_prefix}")
async def revoke_session(session_prefix: str, ctx: dict = Depends(account_session)):
    db = await get_db()
    rows = await sessions.list_user(db, ctx["user"]["id"])
    target = next((r for r in rows if r["id"].startswith(session_prefix)), None)
    if target is None:
        raise HTTPException(status_code=404, detail="session_not_found")
    await sessions.revoke(db, target["id"], "user")
    await db.commit()
    audit.record("auth.session.revoked", user_id=ctx["user"]["id"], by="user")
    return {"ok": True}


# ── password ──────────────────────────────────────────────────────────────────


class PasswordChangeBody(BaseModel):
    current_password: str
    new_password: str


@router.post("/password/change")
async def change_password(body: PasswordChangeBody, request: Request, ctx: dict = Depends(fresh_or_403)):
    db = await get_db()
    uid = ctx["user"]["id"]
    stored = await store.password_hash_of(db, uid)
    if stored:
        await _step_up_open(db, ctx)
    ok, _ = passwords.verify_password(stored or "", body.current_password)
    if stored and not ok:
        raise await _step_up_failed(db, ctx, request, "invalid_credentials", "password_change")
    primary = next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), "")
    try:
        await passwords.validate_new_password(body.new_password, primary.split("@", 1)[0])
    except passwords.WeakPassword as e:
        raise HTTPException(status_code=400, detail={"detail": "weak_password", "reason": e.reason, "hint": e.detail})
    new_hash = passwords.hash_password(body.new_password)
    if stored:
        await db.execute(
            "UPDATE identities SET password_hash = ? WHERE user_id = ? AND provider = 'password'", (new_hash, uid)
        )
    else:
        await store.set_password_identity(db, uid, new_hash)
    revoked = await sessions.revoke_user(db, uid, reason="password_change", keep=ctx["session"]["id"])
    await db.commit()
    audit.record("auth.password.changed", user_id=uid, sessions_revoked=revoked)
    if primary:
        subj, text = emails.t_security("Your password was changed.")
        await emails.send(primary, subj, text)
    return {"ok": True, "sessions_revoked": revoked}


class ForgotBody(BaseModel):
    email: str


@router.post("/password/forgot", status_code=202)
async def forgot_password(body: ForgotBody, request: Request):
    """Always 202. A link goes out only for a known address with a password identity."""
    if mode.effective() == "edge":
        return {"ok": True}
    if not limits.ip_allowed(middleware.client_ip(request)):
        raise HTTPException(status_code=429, detail="too_many_attempts")
    db = await get_db()
    try:
        email = store.normalize_email(body.email)
    except store.InvalidEmail:
        return {"ok": True}
    user = await store.user_by_email(db, email)
    if user and user.get("status") == "active":
        await sessions.void_tokens(db, "reset", user["id"])
        raw = await sessions.issue_token(db, "reset", user["id"], RESET_TTL)
        await db.commit()
        subj, text = emails.t_reset(emails.link(f"/login#reset={raw}"))
        await emails.send(email, subj, text)
        audit.record("auth.password.reset_requested", user_id=user["id"])
    return {"ok": True}


class ResetBody(BaseModel):
    token: str
    new_password: str


@router.post("/password/reset")
async def reset_password(body: ResetBody, response: Response):
    db = await get_db()
    tok = await sessions.consume_token(db, "reset", body.token)
    if tok is None or not tok.get("user_id"):
        raise HTTPException(status_code=400, detail="invalid_token")
    uid = tok["user_id"]
    user = await store.get_user(db, uid)
    if user is None:
        raise HTTPException(status_code=400, detail="invalid_token")
    primary = next((e["email"] for e in await store.emails_of(db, uid) if e["kind"] == "primary"), "")
    try:
        await passwords.validate_new_password(body.new_password, primary.split("@", 1)[0])
    except passwords.WeakPassword as e:
        raise HTTPException(status_code=400, detail={"detail": "weak_password", "reason": e.reason, "hint": e.detail})
    new_hash = passwords.hash_password(body.new_password)
    if await store.password_hash_of(db, uid) is None:
        await store.set_password_identity(db, uid, new_hash)
    else:
        await db.execute(
            "UPDATE identities SET password_hash = ? WHERE user_id = ? AND provider = 'password'", (new_hash, uid)
        )
    # A reset proves control of the mailbox.
    await db.execute(
        "UPDATE user_emails SET verified_at = COALESCE(verified_at, ?) WHERE user_id = ?", (now_str(), uid)
    )
    await sessions.revoke_user(db, uid, reason="password_reset")
    await db.commit()
    audit.record("auth.password.reset", user_id=uid)
    _clear_cookie(response)
    return {"ok": True}


# ── email verification and change ─────────────────────────────────────────────


@router.post("/verify/send", status_code=202)
async def send_verification(ctx: dict = Depends(account_session)):
    db = await get_db()
    primary = next((e for e in ctx["emails"] if e["kind"] == "primary"), None)
    if primary is None or primary.get("verified_at"):
        return {"ok": True, "already_verified": True}
    await sessions.void_tokens(db, "verify", ctx["user"]["id"])
    raw = await sessions.issue_token(db, "verify", ctx["user"]["id"], VERIFY_TTL, {"email": primary["email"]})
    await db.commit()
    subj, text = emails.t_verify(emails.link(f"/api/auth/verify?token={raw}"))
    delivered = await emails.send(primary["email"], subj, text)
    return {"ok": True, "delivered": delivered, "link": None}


@router.get("/verify")
async def verify_email(token: str):
    db = await get_db()
    tok = await sessions.consume_token(db, "verify", token)
    if tok is None:
        return RedirectResponse("/login?verify=invalid", status_code=303)
    email = tok["payload"].get("email")
    await db.execute(
        "UPDATE user_emails SET verified_at = COALESCE(verified_at, ?) WHERE user_id = ? AND email = ?",
        (now_str(), tok["user_id"], email),
    )
    await db.commit()
    audit.record("auth.email.verified", user_id=tok["user_id"], email=email)
    return RedirectResponse("/login?verified=1", status_code=303)


class EmailChangeBody(BaseModel):
    new_email: str


@router.post("/email/change", status_code=202)
async def request_email_change(body: EmailChangeBody, ctx: dict = Depends(fresh_or_403)):
    """Verify the new address (1h); the old address can cancel (24h). Section 4.2."""
    db = await get_db()
    try:
        new_email = store.normalize_email(body.new_email)
    except store.InvalidEmail:
        raise HTTPException(status_code=400, detail="invalid_email")
    uid = ctx["user"]["id"]
    owner = await store.user_by_email(db, new_email)
    if owner and owner["id"] != uid:
        raise HTTPException(status_code=409, detail="email_taken")
    primary = next((e["email"] for e in ctx["emails"] if e["kind"] == "primary"), "")
    if owner and owner["id"] == uid and new_email == primary:
        raise HTTPException(status_code=400, detail="same_email")
    await sessions.void_tokens(db, "email_change", uid)
    await sessions.void_tokens(db, "email_cancel", uid)
    confirm = await sessions.issue_token(db, "email_change", uid, EMAIL_CHANGE_TTL, {"new_email": new_email})
    cancel = await sessions.issue_token(db, "email_cancel", uid, EMAIL_CANCEL_TTL, {"new_email": new_email})
    await db.commit()
    subj, text = emails.t_email_change_new(emails.link(f"/api/auth/email/confirm?token={confirm}"))
    delivered = await emails.send(new_email, subj, text)
    if primary:
        subj2, text2 = emails.t_email_change_old(new_email, emails.link(f"/api/auth/email/cancel?token={cancel}"))
        await emails.send(primary, subj2, text2)
    audit.record("auth.email.change_requested", user_id=uid, new_email=new_email)
    return {"ok": True, "delivered": delivered, "link": None}


@router.get("/email/confirm")
async def confirm_email_change(token: str):
    db = await get_db()
    tok = await sessions.consume_token(db, "email_change", token)
    if tok is None:
        return RedirectResponse("/login?email_change=invalid", status_code=303)
    uid, new_email = tok["user_id"], tok["payload"].get("new_email")
    cancel_live = await db.fetch(
        "SELECT 1 FROM auth_tokens WHERE kind = 'email_cancel' AND user_id = ? AND used_at IS NULL", (uid,)
    )
    if not cancel_live:
        return RedirectResponse("/login?email_change=cancelled", status_code=303)
    owner = await store.user_by_email(db, new_email)
    if owner and owner["id"] != uid:
        return RedirectResponse("/login?email_change=taken", status_code=303)
    await db.execute("UPDATE user_emails SET kind = 'alias' WHERE user_id = ? AND kind = 'primary'", (uid,))
    if owner:
        await db.execute(
            "UPDATE user_emails SET kind = 'primary', verified_at = COALESCE(verified_at, ?) WHERE email = ?",
            (now_str(), new_email),
        )
    else:
        await store.add_email(db, uid, new_email, kind="primary", verified=True)
    await sessions.void_tokens(db, "email_cancel", uid)
    await db.commit()
    audit.record("auth.email.changed", user_id=uid, new_email=new_email)
    return RedirectResponse("/login?email_change=done", status_code=303)


@router.get("/email/cancel")
async def cancel_email_change(token: str):
    db = await get_db()
    tok = await sessions.consume_token(db, "email_cancel", token)
    if tok is None:
        return RedirectResponse("/login?email_change=invalid", status_code=303)
    await sessions.void_tokens(db, "email_change", tok["user_id"])
    await db.commit()
    audit.record("auth.email.change_cancelled", user_id=tok["user_id"])
    return RedirectResponse("/login?email_change=cancelled", status_code=303)


class RemoveAliasBody(BaseModel):
    email: str


@router.post("/email/remove-alias")
async def remove_alias(body: RemoveAliasBody, ctx: dict = Depends(fresh_or_403)):
    db = await get_db()
    email = store.normalize_email(body.email)
    res = await db.execute(
        "DELETE FROM user_emails WHERE user_id = ? AND email = ? AND kind = 'alias'", (ctx["user"]["id"], email)
    )
    if not res.rowcount:
        raise HTTPException(status_code=404, detail="alias_not_found")
    await db.commit()
    audit.record("auth.email.alias_removed", user_id=ctx["user"]["id"], email=email)
    return {"ok": True}


# ── invites (acceptance is public; creation lives on the org router) ──────────


class AcceptInviteBody(BaseModel):
    token: str
    password: str = ""
    display_name: str = ""


class InvitePreview(BaseModel):
    token: str


@router.post("/invites/preview")
async def invite_preview(body: InvitePreview):
    return await _invite_preview(body.token)


@router.get("/invites/{token}", include_in_schema=False)
async def legacy_invite_preview(token: str):
    return await _invite_preview(token)


async def _invite_preview(token: str):
    db = await get_db()
    inv = await _live_invite(db, token)
    if inv is None:
        raise HTTPException(status_code=404, detail="invite_invalid")
    org = await store.get_org(db, inv["org_id"])
    existing = await store.user_by_email(db, inv["email"])
    return {
        "email": inv["email"],
        "org_name": org["name"] if org else inv["org_id"],
        "org_role": inv["org_role"],
        "account_exists": existing is not None,
    }


@router.post("/invites/accept")
async def accept_invite(body: AcceptInviteBody, request: Request, response: Response):
    """Existing account: adds the membership (needs a session with that address). New: creates it."""
    db = await get_db()
    inv = await _live_invite(db, body.token)
    if inv is None:
        raise HTTPException(status_code=404, detail="invite_invalid")
    ctx = middleware.session_ctx(request)
    existing = await store.user_by_email(db, inv["email"])
    if existing is not None:
        if ctx is None or ctx["user"]["id"] != existing["id"]:
            raise HTTPException(status_code=401, detail="login_required")
        if ctx["session"].get("idp_id") and ctx["org_id"] != inv["org_id"]:
            raise HTTPException(status_code=403, detail="org_signin_required")
        uid = existing["id"]
    else:
        try:
            await passwords.validate_new_password(body.password, inv["email"].split("@", 1)[0])
        except passwords.WeakPassword as e:
            raise HTTPException(
                status_code=400, detail={"detail": "weak_password", "reason": e.reason, "hint": e.detail}
            )
        uid = await store.create_user(
            db, display_name=body.display_name.strip() or inv["email"].split("@", 1)[0], email=inv["email"],
            verified=True,
        )
        await db.execute(
            "UPDATE user_emails SET verified_at = COALESCE(verified_at, ?) WHERE email = ?", (now_str(), inv["email"])
        )
        if body.display_name.strip():
            await db.execute("UPDATE users SET display_name = ? WHERE id = ?", (body.display_name.strip(), uid))
        await store.set_password_identity(db, uid, passwords.hash_password(body.password))
    await store.ensure_membership(db, inv["org_id"], uid, inv["org_role"], inv["workspace_roles"])
    await db.execute(
        "UPDATE memberships SET org_role = ?, workspace_roles_json = ?, ended_at = NULL "
        "WHERE org_id = ? AND user_id = ?",
        (inv["org_role"], _json(inv["workspace_roles"]), inv["org_id"], uid),
    )
    await db.execute("UPDATE invites SET accepted_at = ? WHERE id = ?", (now_str(), inv["id"]))
    await orgs.remember(db, uid, inv["org_id"])
    if ctx is None or ctx["user"]["id"] != uid:
        # A new account accepted while another user was signed in: the cookie switches to the new user.
        raw, _ = await sessions.create(
            db, user_id=uid, org_id=inv["org_id"], auth_method="password", assurance="password",
            ip=middleware.client_ip(request), user_agent=request.headers.get("user-agent", ""),
        )
        _set_cookie(response, raw, "password")
    elif ctx["org_id"] != inv["org_id"]:
        await sessions.set_active_org(db, ctx["session"]["id"], inv["org_id"])
    await db.commit()
    audit.record("org.member.joined", org_id=inv["org_id"], user_id=uid, via="invite")
    return {"ok": True, "user_id": uid, "org_id": inv["org_id"]}


async def _live_invite(db, token: str) -> dict | None:
    if not token:
        return None
    rows = await db.fetch(
        "SELECT * FROM invites WHERE token_hash = ? AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > ?",
        (api_keys.hash_key(token), now_str()),
    )
    if not rows:
        return None
    inv = dict(rows[0])
    import json

    inv["workspace_roles"] = json.loads(inv.pop("workspace_roles_json") or "{}")
    return inv


def _json(value) -> str:
    import json

    return json.dumps(value or {})
