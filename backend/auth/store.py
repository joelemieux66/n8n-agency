"""Row access for users, emails, identities, orgs and memberships.

Thin: one function per statement, `?` placeholders via backend.db. No policy
here; callers (bootstrap now, the login routes in phase 1) decide what to write.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from backend.db import Database

DEFAULT_ORG = "default"
ORG_ROLES = ("owner", "admin", "member")
WORKSPACE_ROLES = ("viewer", "operator", "admin")


class InvalidEmail(ValueError):
    pass


def normalize_email(raw: str) -> str:
    """Trim and lowercase. Raises InvalidEmail without exactly one '@' between non-empty parts."""
    email = (raw or "").strip().lower()
    local, sep, domain = email.partition("@")
    if not sep or not local or not domain or "@" in domain or " " in email:
        raise InvalidEmail(raw)
    return email


def is_email(raw: str) -> bool:
    try:
        normalize_email(raw)
        return True
    except InvalidEmail:
        return False


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def legacy_user_id(username: str) -> str:
    """Deterministic id for a users.json entry, so re-running the import is a no-op."""
    return "u_legacy_" + hashlib.sha256(username.encode()).hexdigest()[:16]


# ── orgs ─────────────────────────────────────────────────────────────────────


async def ensure_org(db: Database, org_id: str, name: str) -> None:
    await db.execute(
        "INSERT INTO orgs (id, slug, name) VALUES (?, ?, ?) ON CONFLICT (id) DO NOTHING",
        (org_id, org_id, name),
    )


async def get_org(db: Database, org_id: str) -> dict[str, Any] | None:
    row = await db.fetch("SELECT * FROM orgs WHERE id = ?", (org_id,))
    return dict(row[0]) if row else None


# ── users ────────────────────────────────────────────────────────────────────


async def user_by_email(db: Database, email: str) -> dict[str, Any] | None:
    """The user owning `email` (primary or alias), or None."""
    rows = await db.fetch(
        "SELECT u.* FROM users u JOIN user_emails e ON e.user_id = u.id WHERE e.email = ?",
        (normalize_email(email),),
    )
    return dict(rows[0]) if rows else None


async def get_user(db: Database, user_id: str) -> dict[str, Any] | None:
    rows = await db.fetch("SELECT * FROM users WHERE id = ?", (user_id,))
    return dict(rows[0]) if rows else None


async def create_user(
    db: Database,
    *,
    user_id: str | None = None,
    display_name: str = "",
    email: str | None = None,
    verified: bool = False,
    status: str = "active",
) -> str:
    """Insert a user and, when given, its primary email. Returns the user id.

    Existing id: no-op on the user row; the email is still attached if missing.
    """
    uid = user_id or new_id("u")
    await db.execute(
        "INSERT INTO users (id, display_name, status) VALUES (?, ?, ?) ON CONFLICT (id) DO NOTHING",
        (uid, display_name, status),
    )
    if email:
        await add_email(db, uid, email, kind="primary", verified=verified)
    return uid


async def add_email(db: Database, user_id: str, email: str, *, kind: str = "primary", verified: bool = False) -> None:
    """Attach an address. A primary already present keeps its kind; a foreign owner raises IntegrityError."""
    norm = normalize_email(email)
    if kind == "primary":
        has_primary = await db.fetch(
            "SELECT 1 FROM user_emails WHERE user_id = ? AND kind = 'primary'", (user_id,)
        )
        if has_primary:
            kind = "alias"
    await db.execute(
        "INSERT INTO user_emails (email, user_id, kind, verified_at) "
        "VALUES (?, ?, ?, CASE WHEN ? THEN agd_now() ELSE NULL END) "
        "ON CONFLICT (email) DO NOTHING",
        (norm, user_id, kind, bool(verified)),
    )


async def emails_of(db: Database, user_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT email, kind, verified_at FROM user_emails WHERE user_id = ? ORDER BY kind, email", (user_id,)
    )
    return [dict(r) for r in rows]


# ── identities ───────────────────────────────────────────────────────────────


async def set_password_identity(db: Database, user_id: str, password_hash: str) -> None:
    """Create the password identity; an existing one is left as is."""
    # subject = user_id keeps (provider, subject) unique per user.
    await db.execute(
        "INSERT INTO identities (id, user_id, provider, subject, password_hash) "
        "VALUES (?, ?, 'password', ?, ?) ON CONFLICT (provider, subject) DO NOTHING",
        (new_id("id"), user_id, user_id, password_hash),
    )


async def identities_of(db: Database, user_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT id, provider, subject, created_at, last_used_at FROM identities WHERE user_id = ? ORDER BY provider",
        (user_id,),
    )
    return [dict(r) for r in rows]


async def remove_identity(db: Database, user_id: str, provider: str) -> bool:
    """Drop one non-password identity. Returns False when the user has no such row."""
    res = await db.execute(
        "DELETE FROM identities WHERE user_id = ? AND provider = ? AND provider <> 'password'", (user_id, provider)
    )
    return bool(res.rowcount)


async def password_hash_of(db: Database, user_id: str) -> str | None:
    rows = await db.fetch(
        "SELECT password_hash FROM identities WHERE user_id = ? AND provider = 'password'", (user_id,)
    )
    return rows[0]["password_hash"] if rows else None


# ── memberships ──────────────────────────────────────────────────────────────


async def ensure_membership(
    db: Database,
    org_id: str,
    user_id: str,
    org_role: str,
    workspace_roles: dict[str, str] | None = None,
) -> None:
    """Insert a membership; an existing row keeps its roles."""
    if org_role not in ORG_ROLES:
        raise ValueError(f"unknown org role {org_role!r}")
    for role in (workspace_roles or {}).values():
        if role not in WORKSPACE_ROLES:
            raise ValueError(f"unknown workspace role {role!r}")
    await db.execute(
        "INSERT INTO memberships (org_id, user_id, org_role, workspace_roles_json) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (org_id, user_id) DO NOTHING",
        (org_id, user_id, org_role, json.dumps(workspace_roles or {})),
    )


async def membership(db: Database, org_id: str, user_id: str) -> dict[str, Any] | None:
    rows = await db.fetch(
        "SELECT * FROM memberships WHERE org_id = ? AND user_id = ? AND ended_at IS NULL", (org_id, user_id)
    )
    if not rows:
        return None
    row = dict(rows[0])
    row["workspace_roles"] = json.loads(row.pop("workspace_roles_json") or "{}")
    return row


async def memberships_of(db: Database, user_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT m.*, o.name AS org_name, o.slug AS org_slug FROM memberships m JOIN orgs o ON o.id = m.org_id "
        "WHERE m.user_id = ? AND m.ended_at IS NULL ORDER BY m.created_at",
        (user_id,),
    )
    out = []
    for r in rows:
        row = dict(r)
        row["workspace_roles"] = json.loads(row.pop("workspace_roles_json") or "{}")
        out.append(row)
    return out


# ── api keys ─────────────────────────────────────────────────────────────────


async def upsert_api_key(
    db: Database,
    *,
    key_id: str,
    org_id: str,
    name: str,
    key_hash: str,
    scopes: list[str],
    created_at: str | None = None,
    owner_user_id: str = "",
) -> None:
    """Insert by key_hash; an existing hash is left untouched."""
    await db.execute(
        "INSERT INTO api_keys (id, org_id, owner_user_id, name, key_hash, scopes_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, COALESCE(?, agd_now())) ON CONFLICT (key_hash) DO NOTHING",
        (key_id, org_id, owner_user_id, name, key_hash, json.dumps(scopes), created_at),
    )
