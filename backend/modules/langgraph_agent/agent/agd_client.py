"""Thin sync HTTP client for AgeniusDesk's public v1 API.

Read-scoped X-API-Key auth. Only the Studio/CLI toolset (tools_http.py) uses this;
the dashboard's in-process tools call the modules directly and never touch HTTP.
Env is read per call so this module stays import-safe inside the dashboard.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

_TIMEOUT = 25.0


def _get(path: str, **params: Any) -> Any:
    """GET {AGD_BASE_URL}/api/v1{path} with the read key. Raises on non-2xx."""
    base_url = os.environ.get("AGD_BASE_URL", "http://localhost:3000").rstrip("/")
    api_key = os.environ.get("AGD_API_KEY", "")
    # Drop empty params so we don't send name_contains="" etc.
    clean = {k: v for k, v in params.items() if v not in ("", None)}
    resp = httpx.get(
        f"{base_url}/api/v1{path}",
        headers={"X-API-Key": api_key},
        params=clean,
        timeout=_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()
