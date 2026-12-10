"""Org email domains: claim, DNS TXT verification, lookup (spec sections 5.2, 5.4).

A domain is claimed with a token; `_agd-verify.<domain>` TXT = token proves
control. One org may hold a verified domain at a time (partial unique index).
"""

from __future__ import annotations

import logging
import re
import secrets
from typing import Any

from backend.auth.sessions import now_str
from backend.db import Database

logger = logging.getLogger(__name__)

VERIFY_PREFIX = "_agd-verify"
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class InvalidDomain(ValueError):
    pass


def normalize_domain(raw: str) -> str:
    domain = (raw or "").strip().lower().rstrip(".")
    labels = domain.split(".")
    if len(labels) < 2 or not all(_LABEL.match(x) for x in labels) or len(domain) > 253:
        raise InvalidDomain(raw)
    return domain


def domain_of(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()


def txt_name(domain: str) -> str:
    return f"{VERIFY_PREFIX}.{domain}"


async def lookup_txt(name: str) -> list[str]:
    """TXT records for a name; [] when absent or unresolvable. Tests replace this."""
    try:
        import dns.asyncresolver

        answer = await dns.asyncresolver.resolve(name, "TXT", lifetime=5.0)
    except Exception as e:  # NXDOMAIN, NoAnswer, timeout, no network
        logger.info("TXT lookup %s failed: %s", name, e)
        return []
    out = []
    for rdata in answer:
        out.append("".join(s.decode() if isinstance(s, bytes) else str(s) for s in rdata.strings))
    return out


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    d["txt_name"] = txt_name(d["domain"])
    d["verified"] = bool(d.get("verified_at"))
    return d


async def add(db: Database, org_id: str, domain: str) -> dict[str, Any]:
    """Claim a domain for an org; an existing claim is returned unchanged."""
    token = "agd-verify=" + secrets.token_hex(16)
    await db.execute(
        "INSERT INTO org_domains (org_id, domain, verify_token) VALUES (?, ?, ?) "
        "ON CONFLICT (org_id, domain) DO NOTHING",
        (org_id, domain, token),
    )
    rows = await db.fetch("SELECT * FROM org_domains WHERE org_id = ? AND domain = ?", (org_id, domain))
    return _row(rows[0])


async def list_org(db: Database, org_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch("SELECT * FROM org_domains WHERE org_id = ? ORDER BY domain", (org_id,))
    return [_row(r) for r in rows]


async def remove(db: Database, org_id: str, domain: str) -> bool:
    res = await db.execute("DELETE FROM org_domains WHERE org_id = ? AND domain = ?", (org_id, domain))
    return bool(res.rowcount)


async def verify(db: Database, org_id: str, domain: str) -> tuple[bool, str]:
    """Check the TXT record. (ok, reason): verified | already_verified | txt_missing | claimed_elsewhere."""
    rows = await db.fetch("SELECT * FROM org_domains WHERE org_id = ? AND domain = ?", (org_id, domain))
    if not rows:
        return False, "domain_not_found"
    row = dict(rows[0])
    if row.get("verified_at"):
        return True, "already_verified"
    records = await lookup_txt(txt_name(domain))
    if row["verify_token"] not in [r.strip() for r in records]:
        return False, "txt_missing"
    other = await db.fetch(
        "SELECT org_id FROM org_domains WHERE domain = ? AND verified_at IS NOT NULL AND org_id <> ?",
        (domain, org_id),
    )
    if other:
        return False, "claimed_elsewhere"
    await db.execute(
        "UPDATE org_domains SET verified_at = ? WHERE org_id = ? AND domain = ?", (now_str(), org_id, domain)
    )
    return True, "verified"


async def verified_count(db: Database, org_id: str) -> int:
    rows = await db.fetch(
        "SELECT count(*) AS n FROM org_domains WHERE org_id = ? AND verified_at IS NOT NULL", (org_id,)
    )
    return rows[0]["n"]


async def is_verified(db: Database, org_id: str, domain: str) -> bool:
    rows = await db.fetch(
        "SELECT 1 FROM org_domains WHERE org_id = ? AND domain = ? AND verified_at IS NOT NULL", (org_id, domain)
    )
    return bool(rows)


async def org_for_domain(db: Database, domain: str) -> dict[str, Any] | None:
    """The org that verified `domain`, or None."""
    rows = await db.fetch(
        "SELECT o.* FROM org_domains d JOIN orgs o ON o.id = d.org_id "
        "WHERE d.domain = ? AND d.verified_at IS NOT NULL AND o.deleted_at IS NULL",
        (domain,),
    )
    return dict(rows[0]) if rows else None
