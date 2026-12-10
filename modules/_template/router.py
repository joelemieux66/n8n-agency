"""Routes for the module. The host authenticates and authorizes every request
by route class before it reaches this router and stamps the trusted identity
headers (X-AGD-User, X-AGD-Role); do not add host auth dependencies here."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import _host

router = APIRouter(prefix="/api/my-module", tags=["my-module"])

_ROLE_ORDER = {"viewer": 1, "operator": 2, "admin": 3}
_settings: dict = {"greeting": "Hello"}


def _actor(request: Request) -> str:
    return request.headers.get("x-agd-user") or "unknown"


def _require_operator(request: Request) -> None:
    """Defense in depth: the host already refused a viewer at the route class."""
    role = (request.headers.get("x-agd-role") or "").lower()
    if role and _ROLE_ORDER.get(role, 0) < _ROLE_ORDER["operator"]:
        raise HTTPException(status_code=403, detail="operator role required")


@router.get("/hello")
async def hello(request: Request):
    return {"message": f"{_settings['greeting']}, {_actor(request)}"}


@router.get("/upstream")
async def upstream_status():
    """Example host-mediated call: the host owns the base URL and the token."""
    grant = await _host.http_grant("upstream")
    if grant["status"] != "active":
        return {"reachable": False, "reason": "endpoint not confirmed by the operator", "grant": grant}
    try:
        res = await _host.http_request("upstream", "GET", "/status")
    except _host.HostError as e:
        return {"reachable": False, "reason": str(e), "grant": grant}
    return {"reachable": res["status"] < 500, "status": res["status"], "grant": grant}


class SettingsIn(BaseModel):
    greeting: str


@router.post("/settings")
async def save_settings(payload: SettingsIn, request: Request):
    _require_operator(request)
    _settings["greeting"] = payload.greeting.strip() or "Hello"
    return {"ok": True, "settings": dict(_settings)}
