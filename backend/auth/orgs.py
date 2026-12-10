"""Org lifecycle for cloud mode: slugs, personal orgs, the landing org, leaving (spec sections 4.4, 6.3).

`local` has one org (`default`); `cloud` gives every user a personal org on
first login and lets them create or join more. The landing org is the one
the user used last, else the oldest membership.
"""

from __future__ import annotations

import re
import secrets
from datetime import timedelta
from typing import Any

from backend import workspace_records
from backend.auth import mode, store
from backend.auth.sessions import now_dt, now_str, ts
from backend.db import Database

_SLUG = re.compile(r"[^a-z0-9]+")
RESERVED_SLUGS = {"default", "google", "microsoft", "github", "api", "login", "admin", "new"}
OWNER_WORKSPACE_ROLES = {"*": "admin"}


def slugify(name: str) -> str:
    s = _SLUG.sub("-", (name or "").lower()).strip("-")[:40].strip("-")
    return s or "org"


async def unique_slug(db: Database, name: str) -> str:
    base = slugify(name)
    candidate = base if base not in RESERVED_SLUGS else f"{base}-{secrets.token_hex(2)}"
    while await db.fetch("SELECT 1 FROM orgs WHERE slug = ?", (candidate,)):
        candidate = f"{base}-{secrets.token_hex(2)}"
    return candidate


async def create(db: Database, *, name: str, owner_id: str, personal: bool = False) -> dict[str, Any]:
    """Insert an org with `owner_id` as owner."""
    org_id = store.new_id("o")
    slug = await unique_slug(db, name)
    await db.execute(
        "INSERT INTO orgs (id, slug, name, personal_user_id) VALUES (?, ?, ?, ?)",
        (org_id, slug, name.strip()[:120], owner_id if personal else None),
    )
    await store.ensure_membership(db, org_id, owner_id, "owner", OWNER_WORKSPACE_ROLES)
    await workspace_records.ensure_for_org(db, org_id, slug=slug)
    return await store.get_org(db, org_id)


async def ensure_personal(db: Database, user: dict[str, Any]) -> dict[str, Any]:
    """The user's personal org, created on first need (`<name>'s org`)."""
    rows = await db.fetch("SELECT * FROM orgs WHERE personal_user_id = ? AND deleted_at IS NULL", (user["id"],))
    if rows:
        org = dict(rows[0])
        await store.ensure_membership(db, org["id"], user["id"], "owner", OWNER_WORKSPACE_ROLES)
        await db.execute(
            "UPDATE memberships SET ended_at = NULL WHERE org_id = ? AND user_id = ?", (org["id"], user["id"])
        )
        return org
    name = (user.get("display_name") or "My").strip()
    return await create(db, name=f"{name}'s org", owner_id=user["id"], personal=True)


async def landing_org(db: Database, user: dict[str, Any]) -> str | None:
    """Where a login lands: last used org if still a member, else the oldest membership.

    cloud: a user with no membership gets their personal org. local: `default`
    when the user is a member, else None.
    """
    if not mode.is_cloud():
        m = await store.membership(db, store.DEFAULT_ORG, user["id"])
        return store.DEFAULT_ORG if m else None
    last = user.get("last_org_id")
    if last and await store.membership(db, last, user["id"]):
        return last
    live = await store.memberships_of(db, user["id"])
    if live:
        return live[0]["org_id"]
    org = await ensure_personal(db, user)
    return org["id"]


async def remember(db: Database, user_id: str, org_id: str) -> None:
    await db.execute("UPDATE users SET last_org_id = ? WHERE id = ?", (org_id, user_id))


async def leave(db: Database, org_id: str, user_id: str, *, keep_session: str | None = None) -> dict[str, Any]:
    """End the membership; revoke sessions on that org; disable the user's API keys there.

    Returns {sessions_revoked, api_keys_disabled}. Caller checks the last-owner rule.
    """
    from backend.auth import api_keys

    await db.execute(
        "UPDATE memberships SET ended_at = ? WHERE org_id = ? AND user_id = ? AND ended_at IS NULL",
        (now_str(), org_id, user_id),
    )
    rows = await db.fetch(
        "SELECT id FROM sessions WHERE user_id = ? AND active_org_id = ? AND revoked_at IS NULL", (user_id, org_id)
    )
    revoked = 0
    for r in rows:
        if r["id"] != keep_session:
            await db.execute(
                "UPDATE sessions SET revoked_at = ?, revoked_reason = 'membership_ended' WHERE id = ?",
                (now_str(), r["id"]),
            )
            revoked += 1
    disabled = await api_keys.disable_owned_by(db, org_id, user_id)
    await db.execute("UPDATE users SET last_org_id = NULL WHERE id = ? AND last_org_id = ?", (user_id, org_id))
    return {"sessions_revoked": revoked, "api_keys_disabled": disabled}


async def purge_unverified(db: Database, days: int = 7) -> int:
    """Delete signups that never confirmed their address (section 4.1). Returns the count."""
    cutoff = ts(now_dt() - timedelta(days=days))
    rows = await db.fetch(
        "SELECT id FROM users WHERE status = 'pending_verification' AND created_at < ?", (cutoff,)
    )
    for r in rows:
        uid = r["id"]
        for table in ("auth_tokens", "sessions", "memberships", "recovery_codes", "identities", "user_emails"):
            await db.execute(f"DELETE FROM {table} WHERE user_id = ?", (uid,))
        await db.execute("DELETE FROM users WHERE id = ?", (uid,))
    return len(rows)


def public_view(org: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": org["id"], "slug": org["slug"], "name": org["name"],
        "personal": bool(org.get("personal_user_id")),
    }
