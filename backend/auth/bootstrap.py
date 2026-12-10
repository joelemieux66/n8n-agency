"""Boot-time account bootstrap (spec section 8, data migration).

Runs on every start, idempotent. Steps, each logged and independent:
  1. org `default` exists.
  2. data/users.json entries -> users + user_emails (when the username is an
     address) + a password identity carrying the PBKDF2 hash for rehash on
     first login. The file is left in place; nothing reads it after phase 1.
  3. data/api_keys.json -> api_keys under org default, keyed by key_hash. The
     JSON store stays the live read path until phase 1 switches the public API.
  4. AGD_EDGE_ADMINS -> users (no identity) with owner membership on default.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from backend.auth import store
from backend.config import settings
from backend.db import Database

logger = logging.getLogger(__name__)

LEGACY_HASH_ITERATIONS = 100_000

_ROLE_MAP = {
    "admin": ("admin", {"*": "admin"}),
    "operator": ("member", {"*": "operator"}),
    "viewer": ("member", {"*": "viewer"}),
}


def _users_file() -> Path:
    # The admin package re-exports its APIRouter as `router`; import the module by name.
    import importlib

    admin_router = importlib.import_module("backend.modules.admin.router")
    return Path(admin_router.USERS_FILE)


def _api_keys_file() -> Path:
    from backend.modules.public_api import api_keys

    return Path(api_keys._API_KEYS_FILE)


def _read_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("auth bootstrap: %s unreadable (%s); skipped", path, e)
        return []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def legacy_hash(salt: str, hex_hash: str) -> str:
    """Encode a users.json PBKDF2 hash so phase 1 can verify and rehash it."""
    return f"pbkdf2_sha256${LEGACY_HASH_ITERATIONS}${salt}${hex_hash}"


async def import_legacy_users(db: Database, path: Path | None = None) -> dict[str, int]:
    """users.json -> account rows. Returns counts; `no_email` lists entries with a bare username."""
    path = path or _users_file()
    counts = {"seen": 0, "no_email": 0}
    for entry in _read_json_list(path):
        username = str(entry.get("username") or "").strip()
        if not username:
            continue
        counts["seen"] += 1
        email = username if store.is_email(username) else None
        uid = None
        if email:
            existing = await store.user_by_email(db, email)
            uid = existing["id"] if existing else None
        if uid is None:
            uid = await store.create_user(
                db,
                user_id=store.legacy_user_id(username),
                display_name=str(entry.get("display_name") or username),
                email=email,
                verified=False,
            )
        if not email:
            counts["no_email"] += 1
            logger.warning("auth bootstrap: users.json entry %r has no email; set one before phase 1 login", username)
        salt, hashed = str(entry.get("salt") or ""), str(entry.get("password_hash") or "")
        if salt and hashed:
            await store.set_password_identity(db, uid, legacy_hash(salt, hashed))
        org_role, ws_roles = _ROLE_MAP.get(str(entry.get("role") or "viewer"), _ROLE_MAP["viewer"])
        await store.ensure_membership(db, store.DEFAULT_ORG, uid, org_role, ws_roles)
    return counts


async def import_legacy_api_keys(db: Database, path: Path | None = None) -> int:
    """api_keys.json -> api_keys rows under org default. Returns entries seen."""
    path = path or _api_keys_file()
    seen = 0
    for entry in _read_json_list(path):
        key_hash = str(entry.get("key_hash") or "")
        if not key_hash:
            continue
        seen += 1
        await store.upsert_api_key(
            db,
            key_id=str(entry.get("id") or store.new_id("ak")),
            org_id=store.DEFAULT_ORG,
            name=str(entry.get("name") or ""),
            key_hash=key_hash,
            scopes=[str(entry.get("scope") or "read")],
            created_at=entry.get("created_at") or None,
        )
    return seen


async def seed_edge_admins(db: Database) -> int:
    """AGD_EDGE_ADMINS -> owner memberships on org default. Returns addresses handled."""
    raw = settings.agd_edge_admins or ""
    count = 0
    for part in raw.split(","):
        if not part.strip():
            continue
        try:
            email = store.normalize_email(part)
        except store.InvalidEmail:
            logger.warning("auth bootstrap: AGD_EDGE_ADMINS entry %r is not an email; skipped", part.strip())
            continue
        existing = await store.user_by_email(db, email)
        # The edge proxy asserted this address on every past request, so it counts as verified.
        uid = existing["id"] if existing else await store.create_user(
            db, display_name=email.split("@", 1)[0], email=email, verified=True
        )
        await store.ensure_membership(db, store.DEFAULT_ORG, uid, "owner", {"*": "admin"})
        count += 1
    return count


async def purge_stale_signups(db: Database) -> int:
    """Cloud: signups unconfirmed for 7 days are dropped (spec 4.1)."""
    from backend.auth import mode, orgs

    if not mode.is_cloud():
        return 0
    return await orgs.purge_unverified(db)


async def import_workspaces(db: Database) -> dict[str, int]:
    """config.json workspaces into the table under org default (once); every org has a workspace (spec phase 6)."""
    from backend import workspace_records

    return await workspace_records.import_from_config(db)


async def bootstrap(db: Database) -> dict[str, Any]:
    """Run every step; a failing step is logged and the rest still run."""
    summary: dict[str, Any] = {}
    try:
        await store.ensure_org(db, store.DEFAULT_ORG, "Default")
        summary["org"] = store.DEFAULT_ORG
    except Exception as e:
        logger.exception("auth bootstrap: default org failed: %s", e)
    for name, step in (
        ("workspaces", import_workspaces),
        ("users", import_legacy_users),
        ("api_keys", import_legacy_api_keys),
        ("edge_admins", seed_edge_admins),
        ("stale_signups", purge_stale_signups),
    ):
        try:
            summary[name] = await step(db)
        except Exception as e:
            logger.exception("auth bootstrap: %s failed: %s", name, e)
            summary[name] = None
    try:
        await db.commit()
    except Exception:
        pass
    logger.info("auth bootstrap: %s", summary)
    return summary
