"""Standard Webhooks signing: webhook-id, webhook-timestamp (seconds), webhook-signature v1,<base64 HMAC-SHA256>."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from typing import Optional

from backend.modules.alerts import constants as C

SECRET_PREFIX = "whsec_"


def new_secret() -> str:
    return SECRET_PREFIX + base64.b64encode(secrets.token_bytes(24)).decode()


def _key(secret: str) -> bytes:
    raw = secret[len(SECRET_PREFIX):] if secret.startswith(SECRET_PREFIX) else secret
    try:
        return base64.b64decode(raw)
    except Exception:
        return raw.encode()


def sign(secret: str, message_id: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(_key(secret), f"{message_id}.{timestamp}.".encode() + body, hashlib.sha256)
    return "v1," + base64.b64encode(mac.digest()).decode()


def signing_secrets(config: dict, now: Optional[int] = None) -> list[str]:
    """Current secret first; the replaced one while its rotation window is open."""
    moment = int(time.time()) if now is None else now
    out = [config["secret"]] if config.get("secret") else []
    prev, until = config.get("secret_previous"), config.get("secret_previous_until")
    if prev and until and moment < int(until):
        out.append(prev)
    return out


def headers(config: dict, message_id: str, body: bytes, now: Optional[int] = None) -> dict[str, str]:
    moment = int(time.time()) if now is None else now
    sigs = [sign(s, message_id, moment, body) for s in signing_secrets(config, moment)]
    return {
        "content-type": "application/json",
        "webhook-id": message_id,
        "webhook-timestamp": str(moment),
        "webhook-signature": " ".join(sigs),
    }


def verify(secret: str, hdrs: dict[str, str], body: bytes, now: Optional[int] = None) -> bool:
    """The receiver's side, kept here so the n8n template test has an oracle."""
    moment = int(time.time()) if now is None else now
    try:
        ts = int(hdrs.get("webhook-timestamp", ""))
    except ValueError:
        return False
    if abs(moment - ts) > C.WEBHOOK_TOLERANCE_SEC:
        return False
    expected = sign(secret, hdrs.get("webhook-id", ""), ts, body)
    return any(hmac.compare_digest(expected, s) for s in hdrs.get("webhook-signature", "").split(" ") if s)
