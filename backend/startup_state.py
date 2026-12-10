"""Start-up state per subsystem. The lifespan records it; GET /readyz serves it."""

from __future__ import annotations

import time
from typing import Any, Optional

OK, FAILED = "ok", "failed"
STARTING, READY, DEGRADED, NOT_READY = "starting", "ok", "degraded", "not_ready"

# Subsystems the app cannot run without. A failure in one aborts start-up.
CRITICAL = ("database", "state_store", "auth_bootstrap")
# Auth bootstrap steps that must finish. `stale_signups` is housekeeping and stays soft.
AUTH_REQUIRED_STEPS = ("org", "workspaces", "users", "api_keys", "edge_admins")

_state: dict[str, dict[str, Any]] = {}
_complete = False


def reset() -> None:
    global _complete
    _state.clear()
    _complete = False


def ok(name: str) -> None:
    _state[name] = {"state": OK, "at": int(time.time())}


def failed(name: str, exc: Optional[BaseException] = None) -> None:
    _state[name] = {"state": FAILED, "at": int(time.time()), "error": type(exc).__name__ if exc else ""}


def complete() -> None:
    global _complete
    _complete = True


def failures() -> list[str]:
    return [name for name, s in _state.items() if s["state"] == FAILED]


def auth_bootstrap_failures(summary: Optional[dict]) -> list[str]:
    """Required auth bootstrap steps missing from its summary or recorded as None."""
    return [step for step in AUTH_REQUIRED_STEPS if (summary or {}).get(step) is None]


def snapshot() -> dict:
    """Overall status and each subsystem's state. Carries no error text."""
    bad = failures()
    if not _complete:
        status = STARTING
    elif any(name in CRITICAL for name in bad):
        status = NOT_READY
    else:
        status = DEGRADED if bad else READY
    return {"status": status, "failed": bad, "critical": list(CRITICAL),
            "subsystems": {name: s["state"] for name, s in _state.items()}}
