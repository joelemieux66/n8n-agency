"""/api/auth/saml/{org}: metadata, start, ACS, finish and SLO for org SAML (spec sections 5.1 to 5.3, 5.6).

The ACS is a cross-site POST, so the session cookie (SameSite=Lax) is not
on it. A login sets its cookie on the 303 that follows. Test and step-up
purposes hand their result to a one-time `saml_result` token and redirect
to `finish`, a same-site GET that carries the cookie and completes them.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from backend import audit
from backend.auth import idps, limits, middleware, mode, saml, sessions, sso, store
from backend.auth.sso_web import login_fail, org_by_slug, popup, safe_next
from backend.database import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/saml", tags=["auth"])


def _fail(code: str, org: str, detail: str = "") -> RedirectResponse:
    return login_fail(code, org, detail, clear_cookie=saml.state_cookie_name())


def _popup(purpose: str, ok: bool, error: str = "", summary: dict | None = None, detail: str = ""):
    return popup(purpose, ok, error, summary, detail, clear_cookie=saml.state_cookie_name())


async def _org_and_idp(db, slug: str) -> tuple[dict | None, dict | None]:
    org_row = await org_by_slug(db, slug)
    if org_row is None:
        return None, None
    idp = await idps.get(db, org_row["id"])
    if idp is None or idp["kind"] != "saml":
        return org_row, None
    return org_row, idp


@router.get("/{org}/metadata")
async def metadata(org: str):
    """SP metadata for the IdP admin (public)."""
    db = await get_db()
    org_row, idp = await _org_and_idp(db, org)
    if org_row is None or idp is None:
        return Response("no SAML provider for this organization", status_code=404, media_type="text/plain")
    try:
        xml = saml.sp_metadata_xml(idp, org)
    except saml.SamlError as e:
        return Response(f"{e.code}: {e.detail}", status_code=500, media_type="text/plain")
    return Response(xml, media_type="application/samlmetadata+xml",
                    headers={"Content-Disposition": f'inline; filename="agd-{org}-sp-metadata.xml"'})


@router.get("/{org}/start")
async def start(org: str, request: Request, purpose: str = "login", next: str = "/", login_hint: str = ""):
    if mode.effective() == "edge":
        return _fail("auth_mode_edge", org)
    if not limits.ip_allowed(middleware.client_ip(request)):
        return _fail("too_many_attempts", org)
    db = await get_db()
    org_row, idp = await _org_and_idp(db, org)
    if org_row is None:
        return _fail("org_not_found", org)
    if idp is None:
        return _fail("no_idp", org)
    ctx = middleware.session_ctx(request)
    session_id = None
    if purpose in ("test", "stepup"):
        if ctx is None or ctx["org_id"] != org_row["id"]:
            return _popup(purpose, False, "login_required")
        if purpose == "test" and (ctx.get("membership") or {}).get("org_role") not in ("owner", "admin"):
            return _popup(purpose, False, "org_role_required")
        session_id = ctx["session"]["id"]
    elif purpose != "login":
        return _fail("bad_purpose", org)
    if purpose != "test" and not idp.get("enabled"):
        return _fail("idp_disabled", org)
    try:
        url, state = await saml.begin(
            db, idp=idp, org_slug=org, purpose=purpose, next_path=safe_next(next), session_id=session_id,
        )
    except saml.SamlError as e:
        await db.commit()
        if purpose == "login":
            return _fail(e.code, org, e.detail)
        return _popup(purpose, False, e.code, detail=e.detail)
    await db.commit()
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(value=state, **saml.state_cookie_kwargs())
    return resp


@router.post("/{org}/acs")
async def acs(org: str, request: Request):
    """Assertion consumer service: HTTP-POST binding. CSRF-exempt; the assertion signature is the proof."""
    db = await get_db()
    ip = middleware.client_ip(request)
    form = {k: str(v) for k, v in (await request.form()).items()}
    cookie_state = request.cookies.get(saml.state_cookie_name()) or ""
    org_row, idp = await _org_and_idp(db, org)
    if org_row is None:
        return _fail("org_not_found", org)
    if idp is None:
        return _fail("no_idp", org)
    try:
        payload, claims, bits = await saml.finish(db, idp=idp, org_slug=org, form=form, cookie_state=cookie_state)
    except saml.SamlError as e:
        await db.commit()
        audit.record("auth.sso.refused", outcome="refused", org_id=org_row["id"], idp_id=idp["id"], reason=e.code,
                     detail=e.detail, ip=ip, protocol="saml")
        purpose = await _peek_purpose(db, form.get("RelayState") or "")
        if purpose in ("test", "stepup"):
            return _popup(purpose, False, e.code, detail=e.detail)
        return _fail(e.code, org, e.detail)
    purpose = payload["purpose"] if payload else "login"
    next_path = safe_next(payload.get("next") if payload else "/")

    if purpose in ("test", "stepup"):
        # Hand off to a same-site GET so the session cookie is available.
        token = await sessions.issue_token(
            db, "saml_result", None, saml.RESULT_TTL,
            {"purpose": purpose, "claims": claims, "session_id": payload.get("session_id"), "idp_id": idp["id"],
             "org_id": org_row["id"]},
        )
        await db.commit()
        resp = RedirectResponse(f"/api/auth/saml/{org}/finish?t={token}", status_code=303)
        resp.delete_cookie(saml.state_cookie_name(), path="/")
        return resp

    if not idp.get("enabled"):
        await db.commit()
        return _fail("idp_disabled", org)
    try:
        result = await sso.resolve_login(db, org_row, idp, claims)
    except sso.SsoRefused as e:
        await db.commit()
        audit.record("auth.sso.refused", outcome="refused", org_id=org_row["id"], idp_id=idp["id"], reason=e.code,
                     email=e.detail, ip=ip, protocol="saml")
        return _fail(e.code, org, e.detail if e.code == "sso_not_provisioned" else "")
    user = result["user"]
    raw, _ = await sessions.create(
        db, user_id=user["id"], org_id=org_row["id"], auth_method="saml", assurance="sso", idp_id=idp["id"],
        ip=ip, user_agent=request.headers.get("user-agent", ""), org=org_row,
        idp_name_id=bits["name_id"], idp_session_index=bits["session_index"],
    )
    await db.commit()
    audit.record("auth.sso.login", user_id=user["id"], org_id=org_row["id"], idp_id=idp["id"],
                 email=result["who"]["email"], created=result["created"], protocol="saml",
                 idp_initiated=payload is None, rule=result["rule"]["group"] if result["rule"] else None, ip=ip)
    resp = RedirectResponse(next_path, status_code=303)
    _, max_sec = sessions.lifetimes("saml", org_row)
    resp.set_cookie(value=raw, **sessions.cookie_kwargs(max_sec))
    resp.delete_cookie(saml.state_cookie_name(), path="/")
    return resp


@router.get("/{org}/finish")
async def finish(org: str, request: Request, t: str = ""):
    """Completes a test or step-up begun at the ACS, now that the session cookie is on the request."""
    db = await get_db()
    tok = await sessions.consume_token(db, "saml_result", t)
    if tok is None:
        await db.commit()
        return _popup("test", False, "result_expired")
    p = tok["payload"]
    purpose, claims = p["purpose"], p["claims"]
    org_row = await store.get_org(db, p["org_id"])
    idp = await idps.get_by_id(db, p["idp_id"])
    ctx = middleware.session_ctx(request)
    if org_row is None or idp is None or ctx is None or ctx["session"]["id"] != p.get("session_id"):
        await db.commit()
        return _popup(purpose, False, "session_changed")
    if purpose == "test":
        who = sso.extract(idp, claims)
        rule = sso.match_rule(idp.get("group_role_map") or [], who["groups"])
        summary = {"subject": who["subject"], "email": who["email"], "name": who["name"], "groups": who["groups"],
                   "email_verified": who["email_verified"], "matched_rule": rule["group"] if rule else None,
                   "attributes": sorted(k for k in claims if k not in ("sub", "email_verified")),
                   "by": ctx["user"]["id"]}
        await idps.mark_test(db, idp["id"], True, summary)
        await db.commit()
        audit.record("org.idp.tested", org_id=org_row["id"], idp_id=idp["id"], by=ctx["user"]["id"], ok=True,
                     protocol="saml")
        return _popup("test", True, summary=summary)
    if not await sso.subject_belongs_to(db, idp, claims, ctx["user"]["id"]):
        await db.commit()
        audit.record("auth.sso.refused", outcome="refused", org=org, reason="stepup_subject_mismatch",
                     user_id=ctx["user"]["id"], protocol="saml")
        return _popup("stepup", False, "subject_mismatch", detail="The IdP asserted a different user.")
    await sessions.refresh_assurance(db, ctx["session"]["id"], "sso")
    await db.commit()
    audit.record("auth.sso.login", user_id=ctx["user"]["id"], org_id=org_row["id"], idp_id=idp["id"],
                 purpose="stepup", protocol="saml")
    return _popup("stepup", True)


@router.get("/{org}/slo")
async def slo_get(org: str, request: Request):
    return await _slo(org, request, dict(request.query_params))


@router.post("/{org}/slo")
async def slo_post(org: str, request: Request):
    form = {k: str(v) for k, v in (await request.form()).items()}
    return await _slo(org, request, form)


async def _slo(org: str, request: Request, params: dict[str, str]):
    """IdP LogoutResponse (our SLO completes) or LogoutRequest (IdP-initiated: revoke by NameID, answer)."""
    db = await get_db()
    org_row, idp = await _org_and_idp(db, org)
    if org_row is None or idp is None:
        return _fail("no_idp", org)
    try:
        out = await saml.handle_slo(db, idp=idp, org_slug=org, params=params)
    except saml.SamlError as e:
        await db.commit()
        audit.record("auth.slo.refused", outcome="refused", org_id=org_row["id"], idp_id=idp["id"], reason=e.code,
                     detail=e.detail)
        return _fail(e.code, org, e.detail)
    await db.commit()
    audit.record("auth.slo", org_id=org_row["id"], idp_id=idp["id"], kind=out["kind"], revoked=out["revoked"])
    resp = RedirectResponse(out["redirect"] or "/login?signed_out=1", status_code=303)
    ctx = middleware.session_ctx(request)
    mine = ctx and ctx["session"].get("idp_id") == idp["id"] and ctx["session"].get("idp_name_id") == out.get("name_id")
    if out["kind"] == "response" or mine:
        resp.delete_cookie(sessions.cookie_name(), path="/")
        sessions.clear_instance_cookie(resp)
    return resp


async def _peek_purpose(db, state: str) -> str | None:
    """The purpose of an already-consumed state row (popup vs redirect on failure)."""
    if not state:
        return None
    rows = await db.fetch(
        "SELECT payload_json FROM auth_tokens WHERE token_hash = ? AND kind = 'saml_state'",
        (sessions._hash(state),),
    )
    if not rows:
        return None
    return json.loads(rows[0]["payload_json"] or "{}").get("purpose")
