"""Browser origins allowed to call the API with credentials (spec section 6.4).

AGD_PUBLIC_URL's origin plus AGD_CORS_EXTRA_ORIGINS (comma-separated). No
wildcard: once the session cookie exists, `*` with credentials is a CSRF hole.
Read once at process start, where the CORS middleware is built.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from backend.config import settings

logger = logging.getLogger(__name__)


def origin_of(url: str) -> str:
    """`scheme://host[:port]` of a URL, or "" when it has no scheme or host."""
    parts = urlsplit((url or "").strip())
    if not parts.scheme or not parts.netloc:
        return ""
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def allowed_origins() -> list[str]:
    """Deduplicated origins from AGD_PUBLIC_URL and AGD_CORS_EXTRA_ORIGINS, in order."""
    out: list[str] = []
    candidates = [settings.agd_public_url] + (settings.agd_cors_extra_origins or "").split(",")
    for raw in candidates:
        origin = origin_of(raw)
        if raw.strip() and not origin:
            logger.warning("CORS origin %r ignored: needs scheme and host", raw.strip())
        if origin and origin not in out:
            out.append(origin)
    return out
