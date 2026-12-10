"""AGD_AUTH_MODE resolution (spec section 9.1).

edge  : trusted edge headers or the admin bearer; no accounts. Default when unset.
local : accounts in Postgres, password login, no signup, no billing.
cloud : local plus signup, social sign-in and multi-org (phase 4).
        Billing itself waits for its own spec.
"""

from __future__ import annotations

import logging

from backend.config import settings

logger = logging.getLogger(__name__)

MODES = ("edge", "local", "cloud")
IMPLEMENTED = ("edge", "local", "cloud")

_warned: set[str] = set()


def configured() -> str:
    """The mode from settings, or "" when unset or unknown (unknown logs once)."""
    raw = (settings.agd_auth_mode or "").strip().lower()
    if not raw:
        return ""
    if raw not in MODES:
        if raw not in _warned:
            _warned.add(raw)
            logger.warning("AGD_AUTH_MODE=%r is not one of %s; running as edge", raw, "/".join(MODES))
        return ""
    return raw


def effective() -> str:
    """The mode the process runs in: edge, local or cloud."""
    want = configured()
    if not want:
        return "edge"
    if want in IMPLEMENTED:
        return want
    if want not in _warned:
        _warned.add(want)
        logger.warning("AGD_AUTH_MODE=%s is not available yet; running as local", want)
    return "local"


def is_cloud() -> bool:
    return effective() == "cloud"


def reset_warnings() -> None:
    """Test hook."""
    _warned.clear()
