"""Server-side sessions behind an opaque cookie (spec section 6.1), plus single-use tokens.

Cookie value: 256-bit random. Row id: sha256 of it. Expiry: idle (last_seen +
idle) and absolute (expires_at) both apply. Timestamps are the TEXT UTC format
agd_now() writes, so string comparison is time comparison.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.auth import mode, store
from backend.config import settings
from backend.db import Database

FRESH_SECONDS = 15 * 60
MIN_POLICY_SEC = 300
MAX_POLICY_SEC = 30 * 86400
TS = "%Y-%m-%d %H:%M:%S"


def now_dt() -> datetime:
    return datetime.now(timezone.utc)


def ts(dt: datetime) -> str:
    return dt.strftime(TS)


def now_str() -> str:
    return ts(now_dt())


def parse_ts(value: str) -> datetime:
    return datetime.strptime(value, TS).replace(tzinfo=timezone.utc)


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


# ── cookie ────────────────────────────────────────────────────────────────────


def cookie_name() -> str:
    """`__Host-` prefix under HTTPS (requires Secure, no Domain, Path=/); plain name over http."""
    return "__Host-agd_session" if is_https() else "agd_session"


def is_https() -> bool:
    return (settings.agd_public_url or "").strip().lower().startswith("https://")


INSTANCE_COOKIE = "agd_instance"


def set_instance_cookie(response: Any, instance_id: str) -> None:
    """The session's own selected n8n instance. Lasts for the browser session."""
    response.set_cookie(INSTANCE_COOKIE, instance_id, httponly=True, secure=is_https(), samesite="lax", path="/")


def clear_instance_cookie(response: Any) -> None:
    """Drop the selected instance, so the next request falls back to one the caller can see."""
    response.delete_cookie(INSTANCE_COOKIE, path="/", secure=is_https(), httponly=True, samesite="lax")


def cookie_kwargs(max_age: int) -> dict[str, Any]:
    return {
        "key": cookie_name(),
        "httponly": True,
        "secure": is_https(),
        "samesite": "lax",
        "path": "/",
        "max_age": max_age,
    }


# ── sessions ──────────────────────────────────────────────────────────────────


def lifetimes(auth_method: str, org: dict[str, Any] | None = None) -> tuple[int, int]:
    """(idle_sec, max_sec): method defaults, then the org's session policy (section 6.1)."""
    if auth_method in ("oidc", "saml"):
        idle, max_sec = 8 * 3600, 24 * 3600
    else:
        idle, max_sec = settings.agd_session_idle_sec, settings.agd_session_max_sec
    if org:
        idle = _policy(org.get("session_idle_sec"), idle)
        max_sec = _policy(org.get("session_max_sec"), max_sec)
    return idle, max_sec


def _policy(value: Any, default: int) -> int:
    """An org override, clamped; never above the default in cloud mode."""
    try:
        v = int(value) if value is not None else None
    except (TypeError, ValueError):
        v = None
    if v is None or v < MIN_POLICY_SEC:
        return default
    v = min(v, MAX_POLICY_SEC)
    return min(v, default) if mode.configured() == "cloud" else v


async def create(
    db: Database,
    *,
    user_id: str,
    org_id: str,
    auth_method: str,
    assurance: str,
    ip: str = "",
    user_agent: str = "",
    idp_id: str | None = None,
    org: dict[str, Any] | None = None,
    idp_name_id: str | None = None,
    idp_session_index: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Insert a session. Returns (cookie value, row). `org` supplies the session policy."""
    raw = secrets.token_urlsafe(32)
    sid = _hash(raw)
    _, max_sec = lifetimes(auth_method, org)
    now = now_dt()
    row = {
        "id": sid,
        "user_id": user_id,
        "active_org_id": org_id,
        "auth_method": auth_method,
        "idp_id": idp_id,
        "assurance": assurance,
        "fresh_until": ts(now + timedelta(seconds=FRESH_SECONDS)),
        "ip": ip[:64],
        "user_agent": user_agent[:256],
        "created_at": ts(now),
        "last_seen_at": ts(now),
        "expires_at": ts(now + timedelta(seconds=max_sec)),
        "idp_name_id": idp_name_id or None,
        "idp_session_index": idp_session_index or None,
    }
    await db.execute(
        "INSERT INTO sessions (id, user_id, active_org_id, auth_method, idp_id, assurance, fresh_until, ip, "
        "user_agent, created_at, last_seen_at, expires_at, idp_name_id, idp_session_index) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        tuple(row.values()),
    )
    return raw, row


async def load(db: Database, raw: str) -> dict[str, Any] | None:
    """The live session for a cookie value, or None (unknown, revoked, idle- or max-expired)."""
    if not raw:
        return None
    rows = await db.fetch("SELECT * FROM sessions WHERE id = ? AND revoked_at IS NULL", (_hash(raw),))
    if not rows:
        return None
    row = dict(rows[0])
    if row["auth_method"] in ("oidc", "saml"):
        bound = await db.fetch(
            "SELECT 1 FROM idps WHERE id = ? AND org_id = ? AND enabled = TRUE",
            (row.get("idp_id"), row.get("active_org_id")),
        )
        if not bound:
            return None
    now = now_str()
    org = await store.get_org(db, row["active_org_id"]) if row.get("active_org_id") else None
    row["_org"] = org
    idle_sec, _ = lifetimes(row["auth_method"], org)
    idle_deadline = ts(parse_ts(row["last_seen_at"]) + timedelta(seconds=idle_sec))
    if row["expires_at"] <= now or idle_deadline <= now:
        await db.execute(
            "UPDATE sessions SET revoked_at = ?, revoked_reason = 'expired' WHERE id = ?", (now, row["id"])
        )
        return None
    return row


async def touch(db: Database, row: dict[str, Any]) -> None:
    """Write last_seen_at at most every 5 minutes."""
    if parse_ts(row["last_seen_at"]) + timedelta(minutes=5) < now_dt():
        await db.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (now_str(), row["id"]))


async def refresh_assurance(db: Database, session_id: str, assurance: str) -> None:
    """After an interactive re-authentication: new assurance, fresh window restarts."""
    await db.execute(
        "UPDATE sessions SET assurance = ?, fresh_until = ? WHERE id = ?",
        (assurance, ts(now_dt() + timedelta(seconds=FRESH_SECONDS)), session_id),
    )


def is_fresh(row: dict[str, Any]) -> bool:
    return row["fresh_until"] > now_str()


async def revoke(db: Database, session_id: str, reason: str = "logout") -> None:
    await db.execute(
        "UPDATE sessions SET revoked_at = ?, revoked_reason = ? WHERE id = ? AND revoked_at IS NULL",
        (now_str(), reason, session_id),
    )


async def revoke_user(db: Database, user_id: str, *, reason: str, keep: str | None = None) -> int:
    """Revoke every live session of a user except `keep`. Returns the count."""
    rows = await db.fetch(
        "SELECT id FROM sessions WHERE user_id = ? AND revoked_at IS NULL", (user_id,)
    )
    n = 0
    for r in rows:
        if r["id"] != keep:
            await revoke(db, r["id"], reason)
            n += 1
    return n


async def list_user(db: Database, user_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(
        "SELECT id, auth_method, assurance, ip, user_agent, created_at, last_seen_at, expires_at FROM sessions "
        "WHERE user_id = ? AND revoked_at IS NULL AND expires_at > ? ORDER BY last_seen_at DESC",
        (user_id, now_str()),
    )
    return [dict(r) for r in rows]


async def set_active_org(db: Database, session_id: str, org_id: str) -> None:
    await db.execute(
        "UPDATE sessions SET active_org_id = ? WHERE id = ? "
        "AND (auth_method NOT IN ('oidc', 'saml') OR active_org_id = ?)",
        (org_id, session_id, org_id),
    )


# ── single-use tokens (verify, reset, email change, invites use their own table) ──


async def issue_token(
    db: Database, kind: str, user_id: str | None, ttl_sec: int, payload: dict[str, Any] | None = None,
    raw: str | None = None,
) -> str:
    raw = raw or secrets.token_urlsafe(32)
    await db.execute(
        "INSERT INTO auth_tokens (id, kind, user_id, payload_json, token_hash, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
        (store.new_id("tk"), kind, user_id, json.dumps(payload or {}), _hash(raw),
         ts(now_dt() + timedelta(seconds=ttl_sec))),
    )
    return raw


async def consume_token(db: Database, kind: str, raw: str) -> dict[str, Any] | None:
    """Mark a live token used and return it, or None when unknown, used, expired or the wrong kind."""
    if not raw:
        return None
    now = now_str()
    rows = await db.fetch(
        "UPDATE auth_tokens SET used_at = ? WHERE token_hash = ? AND kind = ? AND used_at IS NULL AND expires_at > ? "
        "RETURNING id, user_id, payload_json",
        (now, _hash(raw), kind, now),
    )
    if not rows:
        return None
    row = dict(rows[0])
    row["payload"] = json.loads(row.pop("payload_json") or "{}")
    return row


async def peek_token(db: Database, kind: str, raw: str) -> dict[str, Any] | None:
    """A live token without marking it used (for challenges that allow retries)."""
    if not raw:
        return None
    rows = await db.fetch(
        "SELECT id, user_id, payload_json FROM auth_tokens WHERE token_hash = ? AND kind = ? AND used_at IS NULL "
        "AND expires_at > ?",
        (_hash(raw), kind, now_str()),
    )
    if not rows:
        return None
    row = dict(rows[0])
    row["payload"] = json.loads(row.pop("payload_json") or "{}")
    return row


async def void_tokens(db: Database, kind: str, user_id: str) -> None:
    """Invalidate every live token of a kind for a user (a later request supersedes earlier ones)."""
    await db.execute(
        "UPDATE auth_tokens SET used_at = ? WHERE kind = ? AND user_id = ? AND used_at IS NULL",
        (now_str(), kind, user_id),
    )
