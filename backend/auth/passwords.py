"""Password hashing, verification and policy (spec section 6.5).

Argon2id for new hashes. `pbkdf2_sha256$<iter>$<salt>$<hex>` from users.json
verifies and reports `needs_rehash`, so the login path upgrades it in place.
"""

from __future__ import annotations

import hashlib
import hmac
import logging

import httpx
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from backend.config import settings

logger = logging.getLogger(__name__)

MIN_LEN = 12
MAX_LEN = 256
LEGACY_PREFIX = "pbkdf2_sha256$"
HIBP_RANGE_URL = "https://api.pwnedpasswords.com/range/"

_hasher = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=1)


class WeakPassword(ValueError):
    """`reason` is a stable code for the UI: too_short, too_long, contains_identity, breached."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored: str, password: str) -> tuple[bool, bool]:
    """(matches, needs_rehash). A malformed hash never matches."""
    if not stored or not password:
        return False, False
    if stored.startswith(LEGACY_PREFIX):
        return _verify_legacy(stored, password), True
    try:
        _hasher.verify(stored, password)
    except (VerifyMismatchError, InvalidHashError):
        return False, False
    except Exception:
        logger.exception("argon2 verify failed")
        return False, False
    return True, _hasher.check_needs_rehash(stored)


def _verify_legacy(stored: str, password: str) -> bool:
    try:
        _, iterations, salt, hex_hash = stored.split("$", 3)
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations)).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(calc, hex_hash)


def check_policy(password: str, *identity_words: str) -> None:
    """Length bounds and no identity fragments (email local part, org name). Raises WeakPassword."""
    if len(password) < MIN_LEN:
        raise WeakPassword("too_short", f"at least {MIN_LEN} characters")
    if len(password) > MAX_LEN:
        raise WeakPassword("too_long", f"at most {MAX_LEN} characters")
    low = password.lower()
    for word in identity_words:
        frag = (word or "").strip().lower()
        if len(frag) >= 4 and frag in low:
            raise WeakPassword("contains_identity", "must not contain your email or organization name")


async def breach_count(password: str, timeout: float = 2.0) -> int | None:
    """Have I Been Pwned k-anonymity range query. None when the check is off or unreachable."""
    if not settings.agd_hibp_check:
        return None
    digest = hashlib.sha1(password.encode()).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(HIBP_RANGE_URL + prefix, headers={"Add-Padding": "true"})
            resp.raise_for_status()
    except Exception as e:
        logger.warning("HIBP range check unavailable (%s); password accepted unchecked", e)
        return None
    for line in resp.text.splitlines():
        cand, _, count = line.partition(":")
        if cand.strip() == suffix:
            try:
                return int(count.strip())
            except ValueError:
                return None
    return 0


async def validate_new_password(password: str, *identity_words: str) -> None:
    """Policy plus breach check. Raises WeakPassword."""
    check_policy(password, *identity_words)
    count = await breach_count(password)
    if count:
        raise WeakPassword("breached", f"seen in {count} known breaches")
