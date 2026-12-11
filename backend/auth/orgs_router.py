"""/api/orgs: create, and per org: settings, members, invites, domains, IdP, SSO pending, API keys.

`{org}` must be the caller's active org. Admin routes need org admin or
owner; owner-only where a role change touches an owner.
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import timedelta
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend import audit
from backend.auth import (
    api_keys,
    domains,
    emails,
    idps,
    ingest_tokens,
    mfa,
    middleware,
    mode,
    oidc,
    orgs,
    saml,
    sessions,
    sso,
    store,
)
from backend.auth.sessions import now_dt, now_str, ts
from backend.auth_gate import _admin_token_ok, edge_identity
from backend.config import encrypt_value, get_workspaces, promote_to_secret
from backend.database import get_db
from backend.roles import INSTALL_ADMIN_DETAIL, _open_edge_hint, edge_admins

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/orgs", tags=["orgs"])

INVITE_TTL_DAYS = 7


# ── access ────────────────────────────────────────────────────────────────────


async def caller(request: Request, org: str) -> dict[str, Any]:
    """{user_id, org_role, display} for the caller on `org`, or 401/404.

    Session: the membership on the active org. Edge mode and the admin token
    apply to `default` only: listed edge admins are owners, other edge
    identities members (read only here). On an open install (edge mode, gate
    off) every caller is a member, whatever the edge header says: organisation
    administration needs the admin token there, like every other
    installation-admin surface.
    """
    ctx = middleware.session_ctx(request)
    if ctx is not None:
        if ctx["org_id"] != org or not ctx.get("membership"):
            raise HTTPException(status_code=404, detail="org_not_found")
        return {"user_id": ctx["user"]["id"], "org_role": ctx["membership"]["org_role"], "session": ctx["session"],
                "user": ctx["user"], "emails": ctx["emails"]}
    if org != store.DEFAULT_ORG:
        raise HTTPException(status_code=404, detail="org_not_found")
    if _admin_token_ok(request):
        return {"user_id": "admin-token", "org_role": "owner", "session": None}
    if mode.effective() == "edge":
        from backend.config import settings

        if not settings.agd_require_auth:
            # Nothing verifies the edge header here, so it names nobody.
            # The refusal names the admin token, so the UI offers the unlock (frontend/js/api.js).
            return {"user_id": "anonymous", "org_role": "member", "session": None,
                    "refusal": INSTALL_ADMIN_DETAIL + _open_edge_hint(request)}
        ident = edge_identity(request)
        if ident:
            role = "owner" if ident.lower() in edge_admins() else "member"
            return {"user_id": ident, "org_role": role, "session": None}
    raise HTTPException(status_code=401, detail="login_required")


def _need(who: dict[str, Any], *roles: str) -> None:
    if who["org_role"] not in roles:
        raise HTTPException(status_code=403, detail=who.get("refusal") or "org_role_required")


def _need_fresh(who: dict[str, Any]) -> None:
    sess = who.get("session")
    if sess is not None and not sessions.is_fresh(sess):
        raise HTTPException(status_code=403, detail={"detail": "step_up_required", "need": "fresh"})


# ── org ───────────────────────────────────────────────────────────────────────


class OrgCreate(BaseModel):
    name: str


@router.post("")
async def create_org(body: OrgCreate, request: Request):
    """Cloud: a new org with the caller as owner; the session moves to it (section 4.4)."""
    if not mode.is_cloud():
        raise HTTPException(status_code=409, detail="single_org_mode")
    ctx = middleware.session_ctx(request)
    if ctx is None:
        raise HTTPException(status_code=401, detail="login_required")
    if ctx["session"].get("idp_id"):
        raise HTTPException(status_code=403, detail="org_signin_required")
    primary = next((e for e in ctx["emails"] if e["kind"] == "primary"), None)
    if primary is None or not primary.get("verified_at"):
        raise HTTPException(status_code=403, detail="email_unverified")
    name = body.name.strip()
    if not name or len(name) > 120:
        raise HTTPException(status_code=400, detail="invalid_name")
    db = await get_db()
    row = await orgs.create(db, name=name, owner_id=ctx["user"]["id"])
    await sessions.set_active_org(db, ctx["session"]["id"], row["id"])
    await orgs.remember(db, ctx["user"]["id"], row["id"])
    await db.commit()
    audit.record("org.created", org_id=row["id"], by=ctx["user"]["id"], name=name)
    return {"ok": True, "org": orgs.public_view(row)}


@router.get("/{org}")
async def get_org(org: str, request: Request):
    who = await caller(request, org)
    db = await get_db()
    row = await store.get_org(db, org)
    if row is None:
        raise HTTPException(status_code=404, detail="org_not_found")
    counts = await db.fetch(
        "SELECT count(*) AS n FROM memberships WHERE org_id = ? AND ended_at IS NULL", (org,)
    )
    idp = await idps.get(db, org)
    return {
        "id": row["id"], "slug": row["slug"], "name": row["name"],
        "sso_mode": row["sso_mode"], "mfa_required": row["mfa_required"],
        "sso_breakglass_owners": bool(row["sso_breakglass_owners"]),
        "session_idle_sec": row["session_idle_sec"], "session_max_sec": row["session_max_sec"],
        "default_workspace_roles": json.loads(row["default_workspace_roles_json"] or "{}"),
        "verified_domains": await domains.verified_count(db, org),
        "idp": None if idp is None else {
            "display_name": idp["display_name"], "kind": idp["kind"], "enabled": bool(idp["enabled"]),
            "last_test_ok_at": idp.get("last_test_ok_at"),
        },
        "sso_prerequisites_missing": await sso.required_prerequisites(db, org),
        "members": counts[0]["n"], "my_role": who["org_role"],
        "personal": bool(row.get("personal_user_id")), "cloud": mode.is_cloud(),
        "owners": await _owner_count(db, org),
    }


@router.post("/{org}/leave")
async def leave_org(org: str, request: Request):
    """End the caller's own membership. The last owner cannot leave (section 4.4)."""
    who = await caller(request, org)
    if who.get("session") is None:
        raise HTTPException(status_code=409, detail="session_required")
    db = await get_db()
    if who["org_role"] == "owner" and await _owner_count(db, org) <= 1:
        raise HTTPException(status_code=409, detail="last_owner")
    out = await orgs.leave(db, org, who["user_id"], keep_session=who["session"]["id"])
    others = await store.memberships_of(db, who["user_id"])
    switched = others[0]["org_id"] if others else None
    if who["session"].get("idp_id"):
        switched = None
    if switched:
        await sessions.set_active_org(db, who["session"]["id"], switched)
        await orgs.remember(db, who["user_id"], switched)
    else:
        await sessions.revoke(db, who["session"]["id"], "membership_ended")
    await db.commit()
    audit.record("org.member.removed", org_id=org, user_id=who["user_id"], by=who["user_id"], via="leave", **out)
    return {"ok": True, "switched_to": switched, **out}


class OrgPatch(BaseModel):
    name: Optional[str] = None
    sso_mode: Optional[str] = None
    sso_breakglass_owners: Optional[bool] = None
    mfa_required: Optional[bool] = None
    session_idle_sec: Optional[int] = None  # 0 resets to the default
    session_max_sec: Optional[int] = None
    default_workspace_roles: Optional[dict[str, str]] = None
    confirm: bool = False


SSO_MODES = ("off", "optional", "required")


@router.patch("/{org}")
async def patch_org(org: str, body: OrgPatch, request: Request):
    """Name: admin. SSO enforcement, break-glass and session policy: owner, fresh (sections 5.4, 6.1)."""
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    if body.name is not None:
        name = body.name.strip()
        if not name or len(name) > 120:
            raise HTTPException(status_code=400, detail="invalid_name")
        await db.execute("UPDATE orgs SET name = ? WHERE id = ?", (name, org))
    if body.mfa_required is not None:
        _need(who, "owner")
        _need_fresh(who)
        if body.mfa_required and not middleware.mfa_satisfied(who):
            raise HTTPException(status_code=409, detail="enroll_first")  # the policy would lock out its author
        await db.execute("UPDATE orgs SET mfa_required = ? WHERE id = ?", (body.mfa_required, org))
        audit.record("org.mfa_required.changed", org_id=org, by=who["user_id"], mfa_required=body.mfa_required)
    policy = (body.sso_mode, body.sso_breakglass_owners, body.session_idle_sec, body.session_max_sec)
    if any(v is not None for v in policy):
        _need(who, "owner")
        _need_fresh(who)
    if body.sso_mode is not None:
        if body.sso_mode not in SSO_MODES:
            raise HTTPException(status_code=400, detail="invalid_sso_mode")
        current = (await store.get_org(db, org))["sso_mode"]
        if body.sso_mode == "required" and current != "required":
            missing = await sso.required_prerequisites(db, org)
            if missing:
                raise HTTPException(status_code=409, detail={"detail": "sso_prerequisites", "missing": missing})
            if not body.confirm:
                raise HTTPException(status_code=409, detail="confirm_required")
        await db.execute("UPDATE orgs SET sso_mode = ? WHERE id = ?", (body.sso_mode, org))
        audit.record("org.sso_mode.changed", org_id=org, by=who["user_id"], sso_mode=body.sso_mode, was=current)
    if body.sso_breakglass_owners is not None:
        await db.execute("UPDATE orgs SET sso_breakglass_owners = ? WHERE id = ?", (body.sso_breakglass_owners, org))
    for field in ("session_idle_sec", "session_max_sec"):
        value = getattr(body, field)
        if value is None:
            continue
        if value != 0 and not (sessions.MIN_POLICY_SEC <= value <= sessions.MAX_POLICY_SEC):
            raise HTTPException(status_code=400, detail={"detail": "invalid_session_policy", "field": field,
                                                         "min": sessions.MIN_POLICY_SEC,
                                                         "max": sessions.MAX_POLICY_SEC})
        await db.execute(f"UPDATE orgs SET {field} = ? WHERE id = ?", (value or None, org))
    if body.default_workspace_roles is not None:
        for role in body.default_workspace_roles.values():
            if role not in store.WORKSPACE_ROLES:
                raise HTTPException(status_code=400, detail="invalid_workspace_role")
        await db.execute(
            "UPDATE orgs SET default_workspace_roles_json = ? WHERE id = ?",
            (json.dumps(body.default_workspace_roles), org),
        )
    await db.commit()
    audit.record("org.updated", org_id=org, by=who["user_id"],
                 fields=body.model_dump(exclude_none=True, exclude={"confirm"}))
    return {"ok": True}


# ── domains ───────────────────────────────────────────────────────────────────


class DomainBody(BaseModel):
    domain: str


@router.get("/{org}/domains")
async def list_domains(org: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    return {"domains": await domains.list_org(db, org)}


@router.post("/{org}/domains")
async def add_domain(org: str, body: DomainBody, request: Request):
    """Claim a domain. The response carries the TXT record to publish; verify when it resolves."""
    who = await caller(request, org)
    _need(who, "owner", "admin")
    try:
        domain = domains.normalize_domain(body.domain)
    except domains.InvalidDomain:
        raise HTTPException(status_code=400, detail="invalid_domain")
    db = await get_db()
    row = await domains.add(db, org, domain)
    await db.commit()
    audit.record("org.domain.added", org_id=org, domain=domain, by=who["user_id"])
    return row


@router.post("/{org}/domains/{domain}/verify")
async def verify_domain(org: str, domain: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    try:
        domain = domains.normalize_domain(domain)
    except domains.InvalidDomain:
        raise HTTPException(status_code=400, detail="invalid_domain")
    ok, reason = await domains.verify(db, org, domain)
    await db.commit()
    if reason == "domain_not_found":
        raise HTTPException(status_code=404, detail=reason)
    if reason == "verified":
        audit.record("org.domain.verified", org_id=org, domain=domain, by=who["user_id"])
    rows = [d for d in await domains.list_org(db, org) if d["domain"] == domain]
    return {"ok": ok, "reason": reason, "domain": rows[0] if rows else None}


@router.delete("/{org}/domains/{domain}")
async def remove_domain(org: str, domain: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    try:
        domain = domains.normalize_domain(domain)
    except domains.InvalidDomain:
        raise HTTPException(status_code=400, detail="invalid_domain")
    org_row = await store.get_org(db, org)
    if org_row and org_row["sso_mode"] == "required" and await domains.is_verified(db, org, domain):
        if await domains.verified_count(db, org) <= 1:
            raise HTTPException(status_code=409, detail="last_verified_domain")
    if not await domains.remove(db, org, domain):
        raise HTTPException(status_code=404, detail="domain_not_found")
    await db.commit()
    audit.record("org.domain.removed", org_id=org, domain=domain, by=who["user_id"])
    return {"ok": True}


# ── idp ───────────────────────────────────────────────────────────────────────


class IdpBody(BaseModel):
    kind: str = "oidc"
    display_name: str = ""
    # oidc
    issuer: str = ""
    client_id: str = ""
    client_secret: Optional[str] = None
    client_secret_ref: Optional[str] = None
    discovery_url: str = ""
    scopes: str = idps.DEFAULT_SCOPES
    prompt: str = ""
    # saml: metadata (URL or XML) fills entity_id / sso_url / slo_url / x509cert; typed values apply without it
    metadata_url: str = ""
    metadata_xml: str = ""
    entity_id: str = ""
    sso_url: str = ""
    slo_url: str = ""
    x509cert: str = ""  # one or more PEM blocks, or a bare base64 body
    name_id_format: str = "unspecified"
    want_assertions_signed: bool = True
    want_response_signed: bool = False
    clock_skew_sec: Optional[int] = None
    allow_idp_initiated: bool = False
    # shared
    attribute_map: dict[str, str] = {}
    group_role_map: list[dict[str, Any]] = []
    jit_provisioning: bool = False
    rp_logout: bool = False
    enabled: bool = False


async def _saml_config(org: str, body: IdpBody, existing: dict | None) -> dict[str, Any]:
    """Resolve IdP endpoints from metadata or the typed fields; keep or mint the SP key pair."""
    old = existing["config"] if existing and existing["kind"] == "saml" else {}
    meta = None
    xml = body.metadata_xml.strip()
    if not xml and body.metadata_url.strip():
        xml = await saml.fetch_metadata(body.metadata_url.strip())
    if xml:
        meta = saml.parse_idp_metadata(xml, body.entity_id.strip() or None)
    if body.x509cert.strip():
        certs = saml.split_certs(body.x509cert)
    else:
        certs = meta["x509certs"] if meta else old.get("x509certs")
    sp_key_ref, sp_cert = old.get("sp_key_ref") or "", old.get("sp_cert") or ""
    if not sp_key_ref or not sp_cert:
        key_pem, sp_cert = saml.generate_sp_keypair(f"agd-saml-sp-{org}")
        sp_key_ref = promote_to_secret(key_pem, "SAML_SP_KEY", org)
    return {
        "metadata_url": body.metadata_url.strip(),
        "entity_id": body.entity_id.strip() or (meta["entity_id"] if meta else old.get("entity_id", "")),
        "sso_url": body.sso_url.strip() or (meta["sso_url"] if meta else old.get("sso_url", "")),
        "slo_url": body.slo_url.strip() or (meta["slo_url"] if meta else old.get("slo_url", "")),
        "x509certs": certs or [],
        "sp_key_ref": sp_key_ref,
        "sp_cert": sp_cert,
        "name_id_format": body.name_id_format,
        "want_assertions_signed": body.want_assertions_signed,
        "want_response_signed": body.want_response_signed,
        "clock_skew_sec": body.clock_skew_sec if body.clock_skew_sec is not None else old.get("clock_skew_sec", 120),
        "allow_idp_initiated": body.allow_idp_initiated,
    }


@router.get("/{org}/idp")
async def get_idp(org: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    org_row = await store.get_org(db, org)
    return {"idp": idps.public_view(await idps.get(db, org), org_row["slug"] if org_row else org)}


@router.put("/{org}/idp")
async def put_idp(org: str, body: IdpBody, request: Request):
    """Create or replace the org's IdP (one per org). Endpoint changes void the last test."""
    who = await caller(request, org)
    _need(who, "owner", "admin")
    _need_fresh(who)
    db = await get_db()
    existing = await idps.get(db, org)
    org_row = await store.get_org(db, org)
    if body.kind not in idps.KINDS:
        raise HTTPException(status_code=400, detail={"detail": "invalid_idp", "message": "kind must be oidc or saml"})
    try:
        if body.kind == "saml":
            cfg = idps.validate_saml_config(await _saml_config(org, body, existing))
        else:
            if body.client_secret_ref:
                raise idps.InvalidIdp("supply the client secret directly")
            old = existing["config"] if existing and existing["kind"] == "oidc" else {}
            ciphertext = old.get("client_secret_ciphertext", "")
            # Whitespace around a pasted secret is not part of it. Only whitespace counts as not supplied.
            client_secret = (body.client_secret or "").strip()
            if client_secret:
                # JSON quoting makes even a literal starting with $ or fernet: plain input to encryption.
                ciphertext = encrypt_value(json.dumps(client_secret))
            cfg = idps.validate_oidc_config({
                "issuer": body.issuer, "client_id": body.client_id, "client_secret_ciphertext": ciphertext,
                "discovery_url": body.discovery_url, "scopes": body.scopes, "prompt": body.prompt,
            })
            if not client_secret and any(
                old.get(key) != cfg[key] for key in ("issuer", "client_id", "discovery_url")
            ):
                # A credential belongs to its configured client and issuer.
                cfg["client_secret_ciphertext"] = ""
        rules = idps.validate_group_role_map(body.group_role_map)
    except idps.InvalidIdp as e:
        raise HTTPException(status_code=400, detail={"detail": "invalid_idp", "message": str(e)})
    except saml.SamlError as e:
        raise HTTPException(status_code=400, detail={"detail": "invalid_idp", "message": f"{e.code}: {e.detail}"})
    if body.kind == "oidc" and body.enabled and not cfg["client_secret_ciphertext"]:
        raise HTTPException(status_code=400, detail={"detail": "invalid_idp", "message": "client_secret is required"})
    if existing and not body.enabled and org_row and org_row["sso_mode"] != "off":
        raise HTTPException(status_code=409, detail="sso_mode_active")
    row = await idps.upsert(
        db, org, kind=body.kind, display_name=body.display_name.strip()[:120] or "SSO", config=cfg,
        attribute_map=body.attribute_map, group_role_map=rules, jit_provisioning=body.jit_provisioning,
        rp_logout=body.rp_logout, enabled=body.enabled,
    )
    if existing and (existing["kind"] != body.kind or idps.endpoints_changed(body.kind, existing["config"], cfg)):
        await db.execute("UPDATE idps SET last_test_ok_at = NULL WHERE id = ?", (row["id"],))
        row["last_test_ok_at"] = None
    oidc.clear_caches()
    await db.commit()
    audit.record("org.idp.updated" if existing else "org.idp.created", org_id=org, idp_id=row["id"],
                 by=who["user_id"], enabled=body.enabled, kind=body.kind,
                 issuer=cfg.get("issuer") or cfg.get("entity_id"))
    return {"idp": idps.public_view(row, org_row["slug"] if org_row else org)}


@router.delete("/{org}/idp")
async def delete_idp(org: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner")
    _need_fresh(who)
    db = await get_db()
    org_row = await store.get_org(db, org)
    if org_row and org_row["sso_mode"] != "off":
        raise HTTPException(status_code=409, detail="sso_mode_active")
    if not await idps.remove(db, org):
        raise HTTPException(status_code=404, detail="idp_not_found")
    await db.commit()
    audit.record("org.idp.removed", org_id=org, by=who["user_id"])
    return {"ok": True}


@router.post("/{org}/idp/test")
async def test_idp(org: str, request: Request):
    """The settings page opens `start` in a popup; the callback records the result (section 5.4)."""
    who = await caller(request, org)
    _need(who, "owner", "admin")
    if who.get("session") is None:
        raise HTTPException(status_code=409, detail="session_required")
    db = await get_db()
    idp = await idps.get(db, org)
    if idp is None:
        raise HTTPException(status_code=404, detail="idp_not_found")
    org_row = await store.get_org(db, org)
    slug = org_row["slug"] if org_row else org
    return {"start": idps.start_path(idp, slug, "test")}


# ── sso pending ───────────────────────────────────────────────────────────────


@router.get("/{org}/sso/pending")
async def list_sso_pending(org: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    return {"pending": await sso.list_pending(db, org)}


@router.delete("/{org}/sso/pending/{email}")
async def dismiss_sso_pending(org: str, email: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    try:
        email = store.normalize_email(email)
    except store.InvalidEmail:
        raise HTTPException(status_code=400, detail="invalid_email")
    if not await sso.clear_pending(db, org, email):
        raise HTTPException(status_code=404, detail="pending_not_found")
    await db.commit()
    return {"ok": True}


# ── members ───────────────────────────────────────────────────────────────────


async def _members(db, org: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT m.user_id, m.org_role, m.workspace_roles_json, m.managed_by, m.created_at, "
        "u.display_name, u.status, u.last_login_at, u.mfa_enabled, "
        "(SELECT email FROM user_emails e WHERE e.user_id = u.id AND e.kind = 'primary') AS email, "
        "(SELECT verified_at FROM user_emails e WHERE e.user_id = u.id AND e.kind = 'primary') AS email_verified_at, "
        "EXISTS (SELECT 1 FROM identities i WHERE i.user_id = u.id AND i.provider = 'password') AS has_password "
        "FROM memberships m JOIN users u ON u.id = m.user_id WHERE m.org_id = ? AND m.ended_at IS NULL "
        "ORDER BY m.created_at",
        (org,),
    )
    out = []
    for r in rows:
        d = dict(r)
        d["workspace_roles"] = json.loads(d.pop("workspace_roles_json") or "{}")
        out.append(d)
    return out


@router.get("/{org}/members")
async def list_members(org: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    return {"members": await _members(db, org)}


class MemberPatch(BaseModel):
    org_role: Optional[str] = None
    workspace_roles: Optional[dict[str, str]] = None


async def _owner_count(db, org: str) -> int:
    rows = await db.fetch(
        "SELECT count(*) AS n FROM memberships WHERE org_id = ? AND org_role = 'owner' AND ended_at IS NULL", (org,)
    )
    return rows[0]["n"]


@router.patch("/{org}/members/{user_id}")
async def patch_member(org: str, user_id: str, body: MemberPatch, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    m = await store.membership(db, org, user_id)
    if m is None:
        raise HTTPException(status_code=404, detail="member_not_found")
    if m.get("managed_by") == "idp":
        raise HTTPException(status_code=409, detail="managed_by_idp")
    touches_owner = m["org_role"] == "owner" or body.org_role == "owner"
    if touches_owner:
        _need(who, "owner")
    if body.org_role is not None:
        if body.org_role not in store.ORG_ROLES:
            raise HTTPException(status_code=400, detail="invalid_org_role")
        if m["org_role"] == "owner" and body.org_role != "owner" and await _owner_count(db, org) <= 1:
            raise HTTPException(status_code=409, detail="last_owner")
        await db.execute(
            "UPDATE memberships SET org_role = ? WHERE org_id = ? AND user_id = ?", (body.org_role, org, user_id)
        )
    if body.workspace_roles is not None:
        for role in body.workspace_roles.values():
            if role not in store.WORKSPACE_ROLES:
                raise HTTPException(status_code=400, detail="invalid_workspace_role")
        await db.execute(
            "UPDATE memberships SET workspace_roles_json = ? WHERE org_id = ? AND user_id = ?",
            (json.dumps(body.workspace_roles), org, user_id),
        )
    await db.commit()
    audit.record("org.member.updated", org_id=org, user_id=user_id, by=who["user_id"],
                 fields=body.model_dump(exclude_none=True))
    return {"ok": True}


@router.post("/{org}/members/{user_id}/mfa/reset")
async def reset_member_mfa(org: str, user_id: str, request: Request):
    """Single-org recovery. A cloud tenant cannot change a global account factor."""
    if mode.is_cloud():
        raise HTTPException(status_code=403, detail="account_recovery_required")
    who = await caller(request, org)
    _need(who, "owner")
    _need_fresh(who)
    db = await get_db()
    m = await store.membership(db, org, user_id)
    if m is None:
        raise HTTPException(status_code=404, detail="member_not_found")
    if m["org_role"] == "owner":
        raise HTTPException(status_code=409, detail="owner_mfa_reset")
    user = await store.get_user(db, user_id)
    if not user or not user.get("mfa_enabled"):
        raise HTTPException(status_code=409, detail="mfa_not_enabled")
    await mfa.disable(db, user_id)
    revoked = await sessions.revoke_user(db, user_id, reason="mfa_reset")
    await db.commit()
    audit.record("auth.mfa.reset_by_admin", org_id=org, user_id=user_id, by=who["user_id"], sessions_revoked=revoked)
    primary = next((e["email"] for e in await store.emails_of(db, user_id) if e["kind"] == "primary"), "")
    if primary:
        subj, text = emails.t_security(
            "An organization owner reset two-factor authentication on your account. Sign in with your password "
            "and enroll again."
        )
        await emails.send(primary, subj, text)
    return {"ok": True, "sessions_revoked": revoked}


@router.delete("/{org}/members/{user_id}")
async def remove_member(org: str, user_id: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    m = await store.membership(db, org, user_id)
    if m is None:
        raise HTTPException(status_code=404, detail="member_not_found")
    if m["org_role"] == "owner":
        _need(who, "owner")
        if await _owner_count(db, org) <= 1:
            raise HTTPException(status_code=409, detail="last_owner")
    if user_id == who["user_id"] and m["org_role"] == "owner":
        raise HTTPException(status_code=409, detail="use_leave")
    await db.execute(
        "UPDATE memberships SET ended_at = ? WHERE org_id = ? AND user_id = ? AND ended_at IS NULL",
        (now_str(), org, user_id),
    )
    revoked = await sessions.revoke_user(db, user_id, reason="membership_ended")
    disabled = await api_keys.disable_owned_by(db, org, user_id)
    await db.commit()
    audit.record("org.member.removed", org_id=org, user_id=user_id, by=who["user_id"],
                 sessions_revoked=revoked, api_keys_disabled=disabled)
    return {"ok": True, "sessions_revoked": revoked, "api_keys_disabled": disabled}


@router.post("/{org}/members/{user_id}/sessions/revoke")
async def revoke_member_sessions(org: str, user_id: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    if await store.membership(db, org, user_id) is None:
        raise HTTPException(status_code=404, detail="member_not_found")
    revoked = await sessions.revoke_user(db, user_id, reason="admin")
    await db.commit()
    audit.record("auth.session.revoked", user_id=user_id, by=who["user_id"], count=revoked)
    return {"ok": True, "sessions_revoked": revoked}


# ── invites ───────────────────────────────────────────────────────────────────


class InviteBody(BaseModel):
    email: str
    org_role: str = "member"
    workspace_roles: dict[str, str] = {"*": "viewer"}


@router.get("/{org}/invites")
async def list_invites(org: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    rows = await db.fetch(
        "SELECT id, email, org_role, workspace_roles_json, invited_by, created_at, expires_at FROM invites "
        "WHERE org_id = ? AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > ? ORDER BY created_at DESC",
        (org, now_str()),
    )
    out = []
    for r in rows:
        d = dict(r)
        d["workspace_roles"] = json.loads(d.pop("workspace_roles_json") or "{}")
        out.append(d)
    return {"invites": out}


@router.post("/{org}/invites")
async def create_invite(org: str, body: InviteBody, request: Request):
    """Cloud invitations prove mailbox possession and must be delivered privately."""
    who = await caller(request, org)
    _need(who, "owner", "admin")
    if body.org_role not in store.ORG_ROLES or body.org_role == "owner":
        raise HTTPException(status_code=400, detail="invalid_org_role")
    for role in body.workspace_roles.values():
        if role not in store.WORKSPACE_ROLES:
            raise HTTPException(status_code=400, detail="invalid_workspace_role")
    db = await get_db()
    try:
        email = store.normalize_email(body.email)
    except store.InvalidEmail:
        raise HTTPException(status_code=400, detail="invalid_email")
    existing = await store.user_by_email(db, email)
    if existing and await store.membership(db, org, existing["id"]):
        raise HTTPException(status_code=409, detail="already_member")
    org_row = await store.get_org(db, org)
    await db.execute(
        "UPDATE invites SET revoked_at = ? WHERE org_id = ? AND email = ? "
        "AND accepted_at IS NULL AND revoked_at IS NULL",
        (now_str(), org, email),
    )
    raw = secrets.token_urlsafe(32)
    inv_id = store.new_id("inv")
    await db.execute(
        "INSERT INTO invites (id, org_id, email, org_role, workspace_roles_json, token_hash, invited_by, expires_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (inv_id, org, email, body.org_role, json.dumps(body.workspace_roles), api_keys.hash_key(raw),
         who["user_id"], ts(now_dt() + timedelta(days=INVITE_TTL_DAYS))),
    )
    await db.commit()
    path = f"/login#invite={raw}"
    subj, text = emails.t_invite(emails.link(path), org_row["name"] if org_row else org, who["user_id"])
    delivered = await emails.send(email, subj, text)
    audit.record("org.member.invited", org_id=org, email=email, org_role=body.org_role, by=who["user_id"],
                 emailed=delivered)
    return {"ok": True, "id": inv_id, "email": email, "link": None if mode.is_cloud() else path, "emailed": delivered}


@router.delete("/{org}/invites/{invite_id}")
async def revoke_invite(org: str, invite_id: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    res = await db.execute(
        "UPDATE invites SET revoked_at = ? WHERE id = ? AND org_id = ? AND accepted_at IS NULL AND revoked_at IS NULL",
        (now_str(), invite_id, org),
    )
    if not res.rowcount:
        raise HTTPException(status_code=404, detail="invite_not_found")
    await db.commit()
    audit.record("org.invite.revoked", org_id=org, invite_id=invite_id, by=who["user_id"])
    return {"ok": True}


# ── api keys ──────────────────────────────────────────────────────────────────


class ApiKeyBody(BaseModel):
    name: str
    scopes: list[str] = ["read"]
    scope: Optional[str] = None  # legacy single-scope form
    workspace_id: Optional[str] = None


@router.get("/{org}/api-keys")
async def list_keys(org: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    return {"api_keys": await api_keys.list_org(db, org)}


@router.post("/{org}/api-keys")
async def create_key(org: str, body: ApiKeyBody, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    _need_fresh(who)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="name_required")
    scopes = [body.scope] if body.scope else body.scopes
    if body.workspace_id and not any(w["id"] == body.workspace_id for w in get_workspaces(org)):
        raise HTTPException(status_code=400, detail="workspace_not_in_org")
    db = await get_db()
    try:
        raw, rec = await api_keys.create(
            db, org_id=org, name=name, scopes=scopes, owner_user_id=who["user_id"], workspace_id=body.workspace_id
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await db.commit()
    audit.record("org.api_key.created", org_id=org, key_id=rec["id"], scopes=scopes, by=who["user_id"])
    return {"key": raw, **rec}


@router.delete("/{org}/api-keys/{key_id}")
async def delete_key(org: str, key_id: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    if not await api_keys.disable(db, org, key_id):
        raise HTTPException(status_code=404, detail="api_key_not_found")
    await db.commit()
    audit.record("org.api_key.disabled", org_id=org, key_id=key_id, by=who["user_id"])
    return {"success": True}


# ── ingest tokens ─────────────────────────────────────────────────────────────


class IngestTokenBody(BaseModel):
    name: str
    kind: str = "webhook"  # webhook | otel


@router.get("/{org}/ingest-tokens")
async def list_ingest_tokens(org: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    return {"ingest_tokens": await ingest_tokens.list_org(db, org), "headers": ingest_tokens.HEADERS}


@router.post("/{org}/ingest-tokens")
async def create_ingest_token(org: str, body: IngestTokenBody, request: Request):
    """Mint a per-org token for the error/message webhooks or the OTLP receiver. The value is shown once."""
    who = await caller(request, org)
    _need(who, "owner", "admin")
    _need_fresh(who)
    db = await get_db()
    try:
        raw, rec = await ingest_tokens.create(db, org_id=org, kind=body.kind, name=body.name, created_by=who["user_id"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await db.commit()
    audit.record("org.ingest_token.created", org_id=org, token_id=rec["id"], kind=body.kind, by=who["user_id"])
    return {"token": raw, "header": ingest_tokens.HEADERS[body.kind], **rec}


@router.delete("/{org}/ingest-tokens/{token_id}")
async def disable_ingest_token(org: str, token_id: str, request: Request):
    who = await caller(request, org)
    _need(who, "owner", "admin")
    db = await get_db()
    if not await ingest_tokens.disable(db, org, token_id):
        raise HTTPException(status_code=404, detail="ingest_token_not_found")
    await db.commit()
    audit.record("org.ingest_token.disabled", org_id=org, token_id=token_id, by=who["user_id"])
    return {"success": True}
