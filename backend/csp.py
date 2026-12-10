"""Content-Security-Policy for the app's responses (docs/security.md, issue #45).

Pure functions: `policy` builds the header value for a kind of page, `headers`
picks the kind from the request path and applies report-only mode. The
middleware in backend/main.py sets the result on every response that does not
carry its own policy.
"""

from __future__ import annotations

import re
from functools import lru_cache

APP = "app"
LOGIN = "login"
API_DOCS = "api_docs"

# What every response carried before the full policy existed. Still enforced in report-only mode.
FRAMING_ONLY = "frame-ancestors 'none'"

# FastAPI's Swagger UI and ReDoc pages load their script and style from a CDN.
API_DOCS_PATHS = frozenset({"/docs", "/redoc", "/api/v1/docs", "/api/v1/redoc"})

POSTHOG_DEFAULT_HOST = "https://us.i.posthog.com"
_HTTPS_ORIGIN = re.compile(r"^https://[A-Za-z0-9.-]+(?::\d{1,5})?$")
_POSTHOG_CLOUD = re.compile(r"^https://(us|eu)\.i\.posthog\.com$")


def analytics_origins(posthog_key: str, posthog_host: str = "") -> tuple[str, ...]:
    """The origins browser analytics needs, or none when no PostHog key is set.

    The host must be an https origin; anything else is ignored. PostHog Cloud
    serves its script from a second host, which is added.
    """
    if not (posthog_key or "").strip():
        return ()
    origin = (posthog_host or "").strip().rstrip("/") or POSTHOG_DEFAULT_HOST
    if not _HTTPS_ORIGIN.match(origin):
        return ()
    cloud = _POSTHOG_CLOUD.match(origin)
    return (origin, f"https://{cloud.group(1)}-assets.i.posthog.com") if cloud else (origin,)


def page_for(path: str) -> str:
    """The kind of page a request path serves."""
    if path == "/login":
        return LOGIN
    if path in API_DOCS_PATHS:
        return API_DOCS
    return APP


@lru_cache(maxsize=32)
def policy(page: str = APP, analytics: tuple[str, ...] = ()) -> str:
    """The Content-Security-Policy value for one kind of page.

    `app`: scripts, styles, fonts, workers and requests from the app's own
    origin only. Inline scripts and styles stay allowed because the views use
    inline event handlers and style attributes. `analytics` origins are added to
    scripts and requests.
    `login`: the same without inline scripts, workers, frames or analytics.
    `api_docs`: framing only.
    """
    if page == API_DOCS:
        return FRAMING_ONLY
    login = page == LOGIN
    extra = () if login else tuple(analytics)
    directives = [
        ("default-src", ("'self'",)),
        ("script-src", ("'self'",) if login else ("'self'", "'unsafe-inline'", *extra)),
        ("style-src", ("'self'", "'unsafe-inline'")),
        ("img-src", ("'self'",) if login else ("'self'", "data:")),
        ("font-src", ("'self'",)),
        ("connect-src", ("'self'", *extra)),
        ("worker-src", ("'none'",) if login else ("'self'",)),
        ("frame-src", ("'none'",) if login else ("'self'",)),
        ("object-src", ("'none'",)),
        ("base-uri", ("'self'",)),
        ("form-action", ("'self'",)),
        ("frame-ancestors", ("'none'",)),
    ]
    return "; ".join(f"{name} {' '.join(sources)}" for name, sources in directives)


def headers(path: str, *, report_only: bool = False, analytics: tuple[str, ...] = ()) -> dict[str, str]:
    """The policy headers for a response to `path`.

    Report-only mode sends the full policy as Content-Security-Policy-Report-Only
    and keeps the framing rule enforced.
    """
    page = page_for(path)
    full = policy(page, tuple(analytics))
    if report_only and page != API_DOCS:
        return {"Content-Security-Policy": FRAMING_ONLY, "Content-Security-Policy-Report-Only": full}
    return {"Content-Security-Policy": full}
