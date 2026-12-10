"""Public API keys in the `api_keys` table (spec section 7). Hashes only; the raw key is shown once.

Scopes: read, trigger (satisfies read), write:instances, write:secrets, admin (satisfies all).
"""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from backend.auth import store
from backend.auth.sessions import now_str
from backend.db import Database

VALID_SCOPES = ("read", "trigger", "write:instances", "write:secrets", "admin")

# scope required -> scopes that satisfy it
_SATISFIES: dict[str, set[str]] = {
    "read": {"read", "trigger", "write:instances", "write:secrets", "admin"},
    "trigger": {"trigger", "admin"},
    "write:instances": {"write:instances", "admin"},
    "write:secrets": {"write:secrets", "admin"},
    "admin": {"admin"},
}


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def satisfies(held: list[str], required: str) -> bool:
    return bool(set(held) & _SATISFIES.get(required, {required}))


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    d["scopes"] = json.loads(d.pop("scopes_json") or "[]")
    d["scope"] = d["scopes"][0] if d["scopes"] else "read"  # legacy single-scope field
    return d


async def create(
    db: Database, *, org_id: str, name: str, scopes: list[str], owner_user_id: str = "", workspace_id: str | None = None
) -> tuple[str, dict[str, Any]]:
    """Mint a key. Returns (raw, record). raw = agd_<base64url>."""
    bad = [s for s in scopes if s not in VALID_SCOPES]
    if bad or not scopes:
        raise ValueError(f"scopes must be from {VALID_SCOPES}")
    raw = "agd_" + secrets.token_urlsafe(32)
    key_id = store.new_id("ak")
    await db.execute(
        "INSERT INTO api_keys (id, org_id, owner_user_id, name, key_prefix, key_hash, scopes_json, workspace_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (key_id, org_id, owner_user_id, name, raw[:12], hash_key(raw), json.dumps(scopes), workspace_id),
    )
    rows = await db.fetch("SELECT * FROM api_keys WHERE id = ?", (key_id,))
    return raw, public(_row(rows[0]))


async def verify(db: Database, raw: str) -> dict[str, Any] | None:
    """The live record for a raw key, or None. Updates last_used_at."""
    if not raw:
        return None
    rows = await db.fetch(
        "SELECT * FROM api_keys WHERE key_hash = ? AND disabled_at IS NULL "
        "AND (expires_at IS NULL OR expires_at > ?)",
        (hash_key(raw), now_str()),
    )
    if not rows:
        return None
    rec = _row(rows[0])
    await db.execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (now_str(), rec["id"]))
    return rec


async def list_org(db: Database, org_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT * FROM api_keys WHERE org_id = ? AND disabled_at IS NULL ORDER BY created_at DESC", (org_id,)
    )
    return [public(_row(r)) for r in rows]


async def disable(db: Database, org_id: str, key_id: str) -> bool:
    res = await db.execute(
        "UPDATE api_keys SET disabled_at = ? WHERE id = ? AND org_id = ? AND disabled_at IS NULL",
        (now_str(), key_id, org_id),
    )
    return bool(res.rowcount)


async def disable_owned_by(db: Database, org_id: str, user_id: str) -> list[str]:
    rows = await db.fetch(
        "UPDATE api_keys SET disabled_at = ? WHERE org_id = ? AND owner_user_id = ? AND disabled_at IS NULL "
        "RETURNING id",
        (now_str(), org_id, user_id),
    )
    return [r["id"] for r in rows]


def public(rec: dict[str, Any]) -> dict[str, Any]:
    """Metadata only; never the hash."""
    return {k: v for k, v in rec.items() if k != "key_hash"}
