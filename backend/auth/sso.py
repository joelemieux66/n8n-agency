"""SSO identity resolution, JIT provisioning, role mapping, enforcement (spec sections 4.3, 5.4, 5.5).

The IdP's subject links to one user via `identities(provider, subject)`;
first contact matches by email. `sso_mode = required` closes password login
for the org's verified domains, owners excepted while break-glass is on.
"""

from __future__ import annotations

import json
from typing import Any

from backend.auth import domains, idps, store
from backend.auth.sessions import now_str
from backend.db import Database

DEFAULT_MEMBER_ROLES = {"*": "viewer"}


class SsoRefused(Exception):
    """A valid assertion AGD will not turn into a session; `code` goes to the user."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def provider_of(idp: dict[str, Any]) -> str:
    return f"{idp['kind']}:{idp['id']}"


def extract(idp: dict[str, Any], claims: dict[str, Any]) -> dict[str, Any]:
    """Apply the attribute map: {subject, email, name, groups, email_verified}."""
    amap = idp["attribute_map"]
    raw_groups = claims.get(amap.get("groups", "groups"))
    if isinstance(raw_groups, str):
        groups = [g.strip() for g in raw_groups.split(",") if g.strip()]
    elif isinstance(raw_groups, list):
        groups = [str(g) for g in raw_groups]
    else:
        groups = []
    email_raw = claims.get(amap.get("email", "email")) or ""
    email = store.normalize_email(email_raw) if store.is_email(str(email_raw)) else ""
    return {
        "subject": str(claims.get("sub") or ""),
        "email": email,
        "name": str(claims.get(amap.get("name", "name")) or claims.get("preferred_username") or "").strip(),
        "groups": groups,
        "email_verified": claims.get("email_verified") is True,
    }


def match_rule(rules: list[dict[str, Any]], groups: list[str]) -> dict[str, Any] | None:
    """First rule whose group the user holds (section 5.5)."""
    held = set(groups)
    for rule in rules or []:
        if rule.get("group") in held:
            return rule
    return None


# ── pending (asserted by the IdP, not provisioned) ───────────────────────────


async def record_pending(db: Database, org_id: str, idp_id: str, who: dict[str, Any]) -> None:
    await db.execute(
        "INSERT INTO sso_pending (org_id, email, idp_id, subject, display_name, groups_json) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (org_id, email) DO UPDATE SET idp_id = EXCLUDED.idp_id, "
        "subject = EXCLUDED.subject, display_name = EXCLUDED.display_name, groups_json = EXCLUDED.groups_json, "
        "attempts = sso_pending.attempts + 1, last_seen_at = ?",
        (org_id, who["email"], idp_id, who["subject"], who["name"], json.dumps(who["groups"]), now_str()),
    )


async def list_pending(db: Database, org_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch("SELECT * FROM sso_pending WHERE org_id = ? ORDER BY last_seen_at DESC", (org_id,))
    out = []
    for r in rows:
        d = dict(r)
        d["groups"] = json.loads(d.pop("groups_json") or "[]")
        out.append(d)
    return out


async def clear_pending(db: Database, org_id: str, email: str) -> bool:
    res = await db.execute("DELETE FROM sso_pending WHERE org_id = ? AND email = ?", (org_id, email))
    return bool(res.rowcount)


# ── resolution ───────────────────────────────────────────────────────────────


async def resolve_login(db: Database, org: dict[str, Any], idp: dict[str, Any], claims: dict[str, Any]) -> dict:
    """Turn validated claims into (user, membership) or raise SsoRefused.

    Require an org-verified email domain, then match the linked subject or an
    existing member's verified primary address. JIT may create new accounts.
    Existing members keep their roles unless a mapping rule matches.
    """
    who = extract(idp, claims)
    if not who["subject"]:
        raise SsoRefused("subject_missing")
    provider = provider_of(idp)
    rows = await db.fetch(
        "SELECT user_id FROM identities WHERE provider = ? AND subject = ?", (provider, who["subject"])
    )
    user = await store.get_user(db, rows[0]["user_id"]) if rows else None
    created = False
    if user is None:
        if not who["email"]:
            raise SsoRefused("email_missing")
        if not await domains.is_verified(db, org["id"], domains.domain_of(who["email"])):
            raise SsoRefused("email_unverified", who["email"])
        user = await store.user_by_email(db, who["email"])
        if user is not None:
            # JIT can create a new account, but cannot attach an unrelated global account.
            primary = await _authorized_primary(db, org["id"], user["id"])
            if primary != who["email"] or not await store.membership(db, org["id"], user["id"]):
                raise SsoRefused("sso_not_provisioned", who["email"])
        else:
            if not idp.get("jit_provisioning"):
                await record_pending(db, org["id"], idp["id"], who)
                raise SsoRefused("sso_not_provisioned", who["email"])
            uid = await store.create_user(
                db, display_name=who["name"] or who["email"].split("@", 1)[0], email=who["email"], verified=True
            )
            user = await store.get_user(db, uid)
            created = True
        await db.execute(
            "INSERT INTO identities (id, user_id, provider, subject, last_used_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (provider, subject) DO NOTHING",
            (store.new_id("id"), user["id"], provider, who["subject"], now_str()),
        )
    elif not await _authorized_primary(db, org["id"], user["id"]):
        # Recheck historical subject links created under the older email-claim policy.
        raise SsoRefused("email_unverified")
    if user.get("status") != "active":
        raise SsoRefused("user_disabled")
    await db.execute(
        "UPDATE identities SET last_used_at = ? WHERE provider = ? AND subject = ?",
        (now_str(), provider, who["subject"]),
    )
    rule = match_rule(idp.get("group_role_map") or [], who["groups"])
    membership = await store.membership(db, org["id"], user["id"])
    if membership is None:
        if not idp.get("jit_provisioning"):
            await record_pending(db, org["id"], idp["id"], who)
            raise SsoRefused("sso_not_provisioned", who["email"])
        default_ws = json.loads(org.get("default_workspace_roles_json") or "{}") or DEFAULT_MEMBER_ROLES
        org_role = rule["org_role"] if rule else "member"
        ws_roles = rule["workspace_roles"] if rule else default_ws
        await store.ensure_membership(db, org["id"], user["id"], org_role, ws_roles)
        await db.execute(
            "UPDATE memberships SET org_role = ?, workspace_roles_json = ?, managed_by = ?, ended_at = NULL "
            "WHERE org_id = ? AND user_id = ?",
            (org_role, json.dumps(ws_roles), "idp" if rule else "admin", org["id"], user["id"]),
        )
        created = True
    elif rule and membership["org_role"] != "owner":
        await db.execute(
            "UPDATE memberships SET org_role = ?, workspace_roles_json = ?, managed_by = 'idp' "
            "WHERE org_id = ? AND user_id = ?",
            (rule["org_role"], json.dumps(rule["workspace_roles"]), org["id"], user["id"]),
        )
    membership = await store.membership(db, org["id"], user["id"])
    if who["email"]:
        await clear_pending(db, org["id"], who["email"])
    await db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_str(), user["id"]))
    return {"user": user, "membership": membership, "who": who, "rule": rule, "created": created}


async def _authorized_primary(db: Database, org_id: str, user_id: str) -> str:
    emails = await store.emails_of(db, user_id)
    primary = next((row["email"] for row in emails if row["kind"] == "primary" and row["verified_at"]), "")
    if primary and await domains.is_verified(db, org_id, domains.domain_of(primary)):
        return primary
    return ""


async def subject_belongs_to(db: Database, idp: dict[str, Any], claims: dict[str, Any], user_id: str) -> bool:
    """Step-up: the assertion must be for the signed-in user (by linked subject, else by email)."""
    sub = str(claims.get("sub") or "")
    rows = await db.fetch(
        "SELECT user_id FROM identities WHERE provider = ? AND subject = ?", (provider_of(idp), sub)
    )
    primary = await _authorized_primary(db, idp["org_id"], user_id)
    if not primary or not sub:
        return False
    if rows:
        return rows[0]["user_id"] == user_id
    who = extract(idp, claims)
    if who["email"] != primary:
        return False
    await db.execute(
        "INSERT INTO identities (id, user_id, provider, subject, last_used_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (provider, subject) DO NOTHING",
        (store.new_id("id"), user_id, provider_of(idp), sub, now_str()),
    )
    return True


# ── routing and enforcement ──────────────────────────────────────────────────


def _sso_block(org: dict[str, Any], idp: dict[str, Any]) -> dict[str, Any]:
    return {"org": org["slug"], "idp_display_name": idp["display_name"] or "SSO", "kind": idp["kind"],
            "start": idps.start_path(idp, org["slug"])}


async def routing(db: Database, email: str) -> dict[str, Any]:
    """The lookup answer for an address (section 5.2, step 3)."""
    org = await domains.org_for_domain(db, domains.domain_of(email))
    if org is None or org.get("sso_mode") == "off":
        return {"method": "password"}
    idp = await idps.enabled_for(db, org["id"])
    if idp is None:
        return {"method": "password"}
    block = _sso_block(org, idp)
    if org["sso_mode"] == "required":
        return {"method": "sso", **block, "breakglass": bool(org.get("sso_breakglass_owners"))}
    return {"method": "password", "sso": block}


async def password_blocked(
    db: Database, org: dict[str, Any], org_role: str | None, emails: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Section 5.4: under `required`, a password login for a verified-domain address is refused.

    Returns the SSO block to show, or None when password is allowed.
    """
    if org.get("sso_mode") != "required":
        return None
    primary = next((e["email"] for e in emails if e["kind"] == "primary"), "")
    if not primary or not await domains.is_verified(db, org["id"], domains.domain_of(primary)):
        return None
    if org_role == "owner" and org.get("sso_breakglass_owners"):
        return None
    idp = await idps.enabled_for(db, org["id"])
    if idp is None:
        return None  # nothing to route to; the owner-facing prerequisite check keeps this state rare
    return _sso_block(org, idp)


async def required_prerequisites(db: Database, org_id: str) -> list[str]:
    """What is missing before `sso_mode` may become `required`."""
    missing = []
    if await domains.verified_count(db, org_id) == 0:
        missing.append("verified_domain")
    idp = await idps.get(db, org_id)
    if idp is None or not idp.get("enabled"):
        missing.append("enabled_idp")
    if idp is not None:
        from datetime import timedelta

        from backend.auth.sessions import now_dt, parse_ts

        ok_at = idp.get("last_test_ok_at")
        if not ok_at or parse_ts(ok_at) < now_dt() - timedelta(hours=24):
            missing.append("recent_test")
    return missing
