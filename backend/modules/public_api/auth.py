"""Public API authentication: X-API-Key header against the `api_keys` table.

Usage in route handlers:

    # Any valid key:
    @router.get("/foo")
    async def foo(key: dict = Depends(verify_api_key)): ...

    # Require a scope (trigger keys satisfy read routes too):
    from .auth import require_scope
    @router.post("/trigger")
    async def trigger(key: dict = Depends(require_scope("trigger"))): ...

The record carries `scopes` (list) and `scope` (first entry, legacy field).
"""

from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyHeader

from backend.auth import api_keys as _keys
from backend.auth import mode
from backend.config import (
    DEFAULT_ORG_ID,
    get_active_instance,
    get_instances,
    get_workspaces,
    use_instance,
    workspace_of,
)
from backend.database import get_db

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=True)


async def verify_api_key(key: str = Depends(_api_key_header)) -> dict:
    """FastAPI dependency: validates X-API-Key and returns the key record."""
    db = await get_db()
    record = await _keys.verify(db, key)
    if record is None:
        raise HTTPException(status_code=401, detail="Invalid API key")
    return record


def require_scope(scope: str):
    """Dependency factory: a dep that requires `scope` (see backend.auth.api_keys for the lattice)."""

    async def _dep(key_info: dict = Depends(verify_api_key)) -> dict:
        held = key_info.get("scopes") or [key_info.get("scope") or ""]  # legacy single-scope records
        if not _keys.satisfies(held, scope):
            raise HTTPException(
                status_code=403,
                detail=f"This endpoint requires scope '{scope}'",
            )
        return key_info

    return _dep


async def key_target(request: Request, key: dict = Depends(verify_api_key)):
    """Bind downstream n8n clients to an instance owned by this authenticated key."""
    org = key["org_id"]
    workspace = key.get("workspace_id")
    allowed_workspaces = {w["id"] for w in get_workspaces(org) if not workspace or w["id"] == workspace}
    instances = [i for i in get_instances() if workspace_of(i) in allowed_workspaces]
    key["instances"] = [{"id": i["id"], "name": i["name"]} for i in instances]
    explicit = request.headers.get("x-agd-instance")
    selected = explicit or (get_active_instance() or {}).get("id")
    target = next((i for i in instances if i["id"] == selected), None)
    if explicit and target is None:
        raise HTTPException(status_code=404, detail="Instance not found")
    with use_instance(target or {}):
        yield


def installation_key(key: dict) -> bool:
    return (key.get("org_id") == DEFAULT_ORG_ID and not key.get("workspace_id")
            and (not mode.is_cloud() or "admin" in key.get("scopes", [])))


def require_installation_key(key: dict = Depends(verify_api_key)) -> None:
    if not installation_key(key):
        raise HTTPException(status_code=403, detail="Installation API key required")


def require_install_admin_key(key: dict = Depends(require_scope("admin"))) -> dict:
    require_installation_key(key)
    return key
