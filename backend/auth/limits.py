"""Login throttles (spec section 6.5).

Account lockout from `login_attempts`: 5 failures in 15 minutes lock the
account; the lock doubles for every further block of 5 failures in 24 hours,
capped at 4 hours. IP rate limit is in-process (per worker): N attempts/minute.
"""

from __future__ import annotations

import time
from collections import deque
from datetime import timedelta

from backend.auth.sessions import now_dt, now_str, parse_ts, ts
from backend.config import settings
from backend.db import Database

WINDOW_MIN = 15
THRESHOLD = 5
BASE_LOCK_MIN = 15
MAX_LOCK_MIN = 240
ESCALATION_HOURS = 24

_ip_hits: dict[str, deque[float]] = {}


def ip_allowed(ip: str) -> bool:
    """Sliding one-minute window per IP. 0 = off."""
    limit = int(settings.agd_login_ip_rate or 0)
    if limit <= 0:
        return True
    now = time.monotonic()
    q = _ip_hits.setdefault(ip or "?", deque())
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def reset_ip_limits() -> None:
    """Test hook."""
    _ip_hits.clear()


async def record(db: Database, email: str, ip: str, ok: bool) -> None:
    await db.execute("INSERT INTO login_attempts (email, ip, ok) VALUES (?, ?, ?)", (email, ip[:64], ok))
    if ok:
        await db.execute("DELETE FROM login_attempts WHERE email = ? AND ok = FALSE", (email,))


async def locked_until(db: Database, email: str) -> str | None:
    """The lock expiry as a timestamp string, or None when the account may try."""
    since = ts(now_dt() - timedelta(hours=ESCALATION_HOURS))
    rows = await db.fetch(
        "SELECT at FROM login_attempts WHERE email = ? AND ok = FALSE AND at > ? ORDER BY at DESC", (email, since)
    )
    stamps = [r["at"] for r in rows]
    if len(stamps) < THRESHOLD:
        return None
    window_start = ts(now_dt() - timedelta(minutes=WINDOW_MIN))
    recent = [s for s in stamps if s > window_start]
    if len(recent) < THRESHOLD:
        return None
    blocks = len(stamps) // THRESHOLD
    lock_min = min(BASE_LOCK_MIN * (2 ** (blocks - 1)), MAX_LOCK_MIN)
    until = ts(parse_ts(recent[0]) + timedelta(minutes=lock_min))  # from the latest failure
    return until if until > now_str() else None


async def prune(db: Database) -> None:
    await db.execute(
        "DELETE FROM login_attempts WHERE at < ?", (ts(now_dt() - timedelta(hours=ESCALATION_HOURS * 2)),)
    )
