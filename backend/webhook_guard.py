"""Guard for the machine-ingest webhooks (/api/errors/webhook, /api/messages/webhook).

Token: the install-wide AGD_WEBHOOK_TOKEN (org `default`) or a per-org ingest
token (backend/auth/ingest_tokens.py), via `x-agd-webhook-token` or Bearer.
The org lands on `request.state.ingest_org`. With no install token a call
without a per-org token is refused, unless AGD_OPEN_INGEST is on (never in
cloud mode). Plus a per-IP+token rate limit
(AGD_INGEST_RATE per minute, 0 = off). Adapted from AgeniusDesk CE `main.py`
(`_legacy_webhook_ok`, `_ingest_rate_ok`).
"""

import hashlib

from fastapi import HTTPException, Request

from backend.auth import ingest_tokens
from backend.config import settings
from backend.ratelimit import TokenBucket, client_ip

_limiter: TokenBucket | None = None
_limiter_rate: int | None = None


def _get_limiter() -> TokenBucket | None:
    global _limiter, _limiter_rate
    rate = int(settings.agd_ingest_rate or 0)
    if rate <= 0:
        return None
    if _limiter is None or _limiter_rate != rate:
        _limiter, _limiter_rate = TokenBucket(rate), rate
    return _limiter


async def webhook_guard(request: Request) -> None:
    """Route dependency: 401 on a bad token, 429 over rate. Sets `request.state.ingest_org`."""
    org = await ingest_tokens.authenticate(request, "webhook", settings.agd_webhook_token)
    if org is None:
        raise HTTPException(status_code=401, detail="Invalid or missing webhook token")
    request.state.ingest_org = org
    limiter = _get_limiter()
    if limiter is None:
        return
    tok = ingest_tokens.supplied(request, "webhook")
    key = f"{client_ip(request)}|{hashlib.sha256(tok.encode()).hexdigest()[:16] if tok else '-'}"
    if not limiter.allow(key):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
