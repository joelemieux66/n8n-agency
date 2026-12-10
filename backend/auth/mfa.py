"""TOTP second factor and recovery codes (spec section 6.6).

The TOTP secret is Fernet-encrypted with the install key and sits on the
user row; enrollment writes it disabled and `confirm` turns it on after a
valid code. Ten recovery codes, Argon2id-hashed, single use; regenerating
replaces the set. Login with MFA on answers `mfa_required` with a
short-lived challenge that `verify` completes.
"""

from __future__ import annotations

import secrets
from typing import Any

import pyotp
import segno

from backend.auth import passwords
from backend.auth.sessions import now_str
from backend.config import decrypt_value, encrypt_value
from backend.db import Database

ISSUER = "AGD"
DIGITS = 6
STEP = 30
WINDOW = 1  # one step of skew either side
RECOVERY_COUNT = 10
CHALLENGE_TTL = 300


class InvalidCode(ValueError):
    pass


# ── secrets and codes ─────────────────────────────────────────────────────────


def new_secret() -> str:
    return pyotp.random_base32(length=32)


def otpauth_uri(secret: str, account: str, issuer: str = ISSUER) -> str:
    return pyotp.TOTP(secret, digits=DIGITS, interval=STEP).provisioning_uri(name=account, issuer_name=issuer)


def qr_svg(uri: str) -> str:
    """Inline SVG for the enrollment page (no external image, no data leaves the browser)."""
    return segno.make(uri, error="m").svg_inline(scale=4, border=2)


def code_ok(secret: str, code: str) -> bool:
    digits = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(digits) != DIGITS:
        return False
    return pyotp.TOTP(secret, digits=DIGITS, interval=STEP).verify(digits, valid_window=WINDOW)


def current_code(secret: str) -> str:
    """For tests and the enrollment self-check."""
    return pyotp.TOTP(secret, digits=DIGITS, interval=STEP).now()


def new_recovery_codes() -> list[str]:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    out = []
    for _ in range(RECOVERY_COUNT):
        raw = "".join(secrets.choice(alphabet) for _ in range(10))
        out.append(f"{raw[:5]}-{raw[5:]}")
    return out


def _norm_recovery(code: str) -> str:
    return "".join(ch for ch in (code or "").lower() if ch.isalnum())


# ── user state ────────────────────────────────────────────────────────────────


def secret_of(user: dict[str, Any]) -> str:
    enc = user.get("mfa_secret_enc") or ""
    if not enc:
        return ""
    plain = decrypt_value(enc)
    return "" if plain == enc else plain


async def start_enrollment(db: Database, user_id: str) -> str:
    """Write a new disabled secret; returns it in the clear for the QR."""
    secret = new_secret()
    await db.execute(
        "UPDATE users SET mfa_secret_enc = ?, mfa_enabled = FALSE WHERE id = ?", (encrypt_value(secret), user_id)
    )
    return secret


async def enable(db: Database, user_id: str) -> list[str]:
    """Turn the pending secret on and issue a fresh recovery set."""
    await db.execute("UPDATE users SET mfa_enabled = TRUE WHERE id = ?", (user_id,))
    return await regenerate_recovery(db, user_id)


async def disable(db: Database, user_id: str) -> None:
    await db.execute("UPDATE users SET mfa_enabled = FALSE, mfa_secret_enc = NULL WHERE id = ?", (user_id,))
    await db.execute("DELETE FROM recovery_codes WHERE user_id = ?", (user_id,))


async def regenerate_recovery(db: Database, user_id: str) -> list[str]:
    codes = new_recovery_codes()
    await db.execute("DELETE FROM recovery_codes WHERE user_id = ?", (user_id,))
    for code in codes:
        await db.execute(
            "INSERT INTO recovery_codes (user_id, code_hash) VALUES (?, ?)",
            (user_id, passwords.hash_password(_norm_recovery(code))),
        )
    return codes


async def recovery_left(db: Database, user_id: str) -> int:
    rows = await db.fetch(
        "SELECT count(*) AS n FROM recovery_codes WHERE user_id = ? AND used_at IS NULL", (user_id,)
    )
    return int(rows[0]["n"]) if rows else 0


async def consume_recovery(db: Database, user_id: str, code: str) -> bool:
    """Burn a matching unused recovery code. Returns False when none matches."""
    norm = _norm_recovery(code)
    if len(norm) != 10:
        return False
    rows = await db.fetch(
        "SELECT code_hash FROM recovery_codes WHERE user_id = ? AND used_at IS NULL", (user_id,)
    )
    for r in rows:
        ok, _ = passwords.verify_password(r["code_hash"], norm)
        if ok:
            await db.execute(
                "UPDATE recovery_codes SET used_at = ? WHERE user_id = ? AND code_hash = ?",
                (now_str(), user_id, r["code_hash"]),
            )
            return True
    return False


async def check(db: Database, user: dict[str, Any], code: str) -> str:
    """A TOTP code or a recovery code for an enrolled user. Returns 'totp' | 'recovery'; raises InvalidCode."""
    secret = secret_of(user)
    if not user.get("mfa_enabled") or not secret:
        raise InvalidCode("mfa_not_enabled")
    if code_ok(secret, code):
        return "totp"
    if await consume_recovery(db, user["id"], code):
        return "recovery"
    raise InvalidCode("invalid_code")


def satisfied_by(session: dict[str, Any], user: dict[str, Any]) -> bool:
    """Does this session meet an org's `mfa_required`? SSO sessions do (the IdP owns the factor)."""
    if session.get("auth_method") in ("oidc", "saml"):
        return True
    return bool(user.get("mfa_enabled"))
