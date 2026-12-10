"""Per-org machine-ingest tokens (login spec phase 6, section 7).

A token names the org an ingest call lands in: `/api/errors/webhook`,
`/api/messages/webhook` and the OTLP receiver stamp that `org_id` on what
they store. The install-wide `AGD_WEBHOOK_TOKEN` / `AGD_OTEL_TOKEN` keep
working and mean org `default`. A call with no token is refused unless
`AGD_OPEN_INGEST` is on. Values are stored hashed; the raw token is
shown once at creation.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any, Optional

from starlette.requests import Request

from backend.auth import mode, store
from backend.auth.sessions import now_str
from backend.config import settings
from backend.db import Database

KINDS = ("webhook", "otel")
HEADERS = {"webhook": "x-agd-webhook-token", "otel": "x-agd-otel-token"}
PREFIX = "agdi_"
COLS = "id, org_id, kind, name, token_prefix, created_by, created_at, last_used_at, disabled_at"


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def supplied(request: Request, kind: str) -> str:
    """The token on the request: the kind's header, else a Bearer."""
    tok = (request.headers.get(HEADERS[kind]) or "").strip()
    if tok:
        return tok
    auth = request.headers.get("authorization") or ""
    return auth[7:].strip() if auth[:7].lower() == "bearer " else ""


def public(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: rec.get(k) for k in COLS.split(", ")}


async def create(db: Database, *, org_id: str, kind: str, name: str, created_by: str = "") -> tuple[str, dict]:
    """Mint a token. Returns (raw value, public record); the raw value is never stored."""
    if kind not in KINDS:
        raise ValueError("kind must be webhook or otel")
    name = (name or "").strip()
    if not name:
        raise ValueError("name_required")
    raw = f"{PREFIX}{kind}_{secrets.token_hex(20)}"
    tid = store.new_id("it")
    await db.execute(
        "INSERT INTO ingest_tokens (id, org_id, kind, name, token_prefix, token_hash, created_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (tid, org_id, kind, name[:80], raw[:16], hash_token(raw), created_by),
    )
    rows = await db.fetch(f"SELECT {COLS} FROM ingest_tokens WHERE id = ?", (tid,))
    return raw, public(dict(rows[0]))


async def list_org(db: Database, org_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch(f"SELECT {COLS} FROM ingest_tokens WHERE org_id = ? ORDER BY created_at, id", (org_id,))
    return [public(dict(r)) for r in rows]


async def disable(db: Database, org_id: str, token_id: str) -> bool:
    res = await db.execute(
        "UPDATE ingest_tokens SET disabled_at = ? WHERE id = ? AND org_id = ? AND disabled_at IS NULL",
        (now_str(), token_id, org_id),
    )
    return bool(getattr(res, "rowcount", 0))


async def verify(db: Database, kind: str, raw: str) -> Optional[dict[str, Any]]:
    """The live token record for a raw value of `kind`, or None."""
    rows = await db.fetch(
        f"SELECT {COLS} FROM ingest_tokens WHERE token_hash = ? AND kind = ? AND disabled_at IS NULL",
        (hash_token(raw), kind),
    )
    if not rows:
        return None
    rec = dict(rows[0])
    await db.execute("UPDATE ingest_tokens SET last_used_at = ? WHERE id = ?", (now_str(), rec["id"]))
    return rec


async def authenticate(request: Request, kind: str, env_token: str) -> Optional[str]:
    """The org an ingest call is attributed to, or None when refused.

    A per-org token names its org. The install-wide env token names org
    `default`. With no env token the call is refused, unless AGD_OPEN_INGEST
    is on (org `default`). Cloud mode never accepts a call without a token.
    """
    tok = supplied(request, kind)
    if tok.startswith(PREFIX):
        from backend.database import get_db

        rec = await verify(await get_db(), kind, tok)
        return rec["org_id"] if rec else None
    if env_token:
        return store.DEFAULT_ORG if tok and hmac.compare_digest(tok.encode(), env_token.encode()) else None
    return store.DEFAULT_ORG if open_without_token() else None


def open_without_token() -> bool:
    """Whether a receiver with no install token accepts a call that carries none."""
    return bool(settings.agd_open_ingest) and not mode.is_cloud()
