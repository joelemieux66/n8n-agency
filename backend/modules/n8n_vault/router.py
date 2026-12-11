"""External Secrets provider connections on a licensed n8n, driven over the session transport.

n8n 2.37 keys named connections by NAME (`/rest/secret-providers/connections/{name}`).
AGD never stores or echoes provider settings; secret-typed fields accept a `$NAME`
reference into the AGD secrets store, resolved at call time.
"""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend import audit, features, n8n_session
from backend.auth_gate import require_role, require_trusted_request
from backend.config import get_instance_by_id, resolve_ref
from backend.roles import authorize_secret_references
from backend.workspaces import current_workspace, in_scope

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/n8n/secret-providers", tags=["n8n-secret-providers"])
_READ = [Depends(require_trusted_request), Depends(require_role("viewer"))]
_WRITE = [Depends(require_trusted_request), Depends(require_role("operator"))]
TYPES_PATH = "/rest/secret-providers/types"
CONN_PATH = "/rest/secret-providers/connections"
PUBLIC_CONN_KEYS = ("id", "name", "type", "state", "isEnabled", "secretsCount", "projects", "createdAt", "updatedAt")


class ConnectionRequest(BaseModel):
    name: str
    type: str
    settings: dict[str, Any]
    is_global: bool = True
    project_ids: list[str] = []


def _inst(instance_id: str, workspace: str) -> dict:
    inst = get_instance_by_id(instance_id)
    if not inst or not in_scope(instance_id, workspace):
        raise HTTPException(status_code=404, detail="Instance not found")
    return inst


def _availability(inst: dict) -> tuple[bool, str]:
    if not n8n_session.has_login(inst):
        return False, "No n8n owner login stored for this instance (edit the instance and add one)."
    caps = inst.get("capabilities") or {}
    ent = caps.get("enterprise") or {}
    if caps and not ent.get("externalSecrets", caps.get("licensed")):
        return False, "External Secrets is not licensed on this instance."
    return True, ""


def _public(conn: dict) -> dict:
    return {k: conn.get(k) for k in PUBLIC_CONN_KEYS if k in conn}


def _type_view(t: dict) -> dict:
    props = []
    for p in t.get("properties") or []:
        opts = p.get("typeOptions") or {}
        props.append(
            {
                "name": p.get("name"),
                "displayName": p.get("displayName") or p.get("name"),
                "type": p.get("type"),
                "required": bool(p.get("required")),
                "secret": opts.get("password") is True,
                "default": p.get("default"),
                "options": [o.get("value") for o in (p.get("options") or []) if isinstance(o, dict)],
            }
        )
    return {"type": t.get("type"), "displayName": t.get("displayName") or t.get("type"), "properties": props}


async def _call(inst: dict, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    try:
        return await n8n_session.rest(inst, method, path, json=body)
    except n8n_session.SessionUnavailable as e:
        raise HTTPException(status_code=409, detail=str(e))


def _resolve_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """`$NAME` values become the stored secret; a dangling ref is refused."""
    out = {}
    for k, v in settings.items():
        if isinstance(v, str) and v.startswith("$") and len(v) > 1:
            resolved = resolve_ref(v)
            if resolved == v:
                raise HTTPException(status_code=400, detail=f"Secret reference {v} for '{k}' is not in the AGD store")
            out[k] = resolved
        else:
            out[k] = v
    return out


@router.get("/instances/{instance_id}", dependencies=_READ)
async def list_connections(instance_id: str, workspace: str = Depends(current_workspace)):
    """Provider types the instance offers and its connections (settings never included)."""
    inst = _inst(instance_id, workspace)
    available, reason = _availability(inst)
    out: dict[str, Any] = {
        "instance_id": instance_id,
        "available": available,
        "reason": reason,
        "types": [],
        "connections": [],
    }
    if not available:
        return out
    st, body = await _call(inst, "GET", TYPES_PATH)
    if st == 200:
        out["types"] = [_type_view(t) for t in (n8n_session.unwrap(body) or []) if isinstance(t, dict)]
    elif st == 403:
        out.update(
            available=False, reason="n8n refused the secret-providers API (feature not licensed on this instance)."
        )
        return out
    st, body = await _call(inst, "GET", CONN_PATH)
    if st != 200:
        raise HTTPException(status_code=502, detail=f"n8n answered HTTP {st} listing connections")
    out["connections"] = [_public(c) for c in (n8n_session.unwrap(body) or []) if isinstance(c, dict)]
    return out


@router.post("/instances/{instance_id}", dependencies=_WRITE, status_code=201)
async def create_connection(instance_id: str, req: ConnectionRequest, request: Request,
                            workspace: str = Depends(current_workspace)):
    """Create a named provider connection, then test and reload it."""
    features.require("external_secrets")
    inst = _inst(instance_id, workspace)
    await authorize_secret_references(request, *req.settings.values())
    available, reason = _availability(inst)
    if not available:
        raise HTTPException(status_code=409, detail=reason)
    name = req.name.strip()
    if not name or not name.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(status_code=400, detail="name must be letters, digits, - or _")
    body = {
        "providerKey": name,
        "type": req.type,
        "settings": _resolve_settings(req.settings),
        "isGlobal": req.is_global,
        "projectIds": req.project_ids,
    }
    st, out = await _call(inst, "POST", CONN_PATH, body)
    if st not in (200, 201):
        raise HTTPException(status_code=502, detail=f"n8n refused the connection: HTTP {st} {_err(out)}")
    test = await _test(inst, name)
    if test.get("success"):
        await _call(inst, "POST", f"{CONN_PATH}/{name}/reload", {})
    audit.record(
        "n8n.secret_provider.create", instance_id=instance_id, name=name, type=req.type, ok=test.get("success")
    )
    st, out = await _call(inst, "GET", f"{CONN_PATH}/{name}")
    conn = _public(n8n_session.unwrap(out)) if st == 200 else {"name": name, "type": req.type}
    return {"connection": conn, "test": test}


async def _test(inst: dict, name: str) -> dict:
    st, out = await _call(inst, "POST", f"{CONN_PATH}/{name}/test", {})
    data = n8n_session.unwrap(out) if st == 200 else {}
    if not isinstance(data, dict):
        data = {}
    return {
        "success": bool(data.get("success")),
        "state": data.get("testState") or "",
        "error": data.get("error") or ("" if st == 200 else f"HTTP {st}"),
    }


def _err(out: Any) -> str:
    if isinstance(out, dict):
        return str(out.get("message") or out.get("error") or "")[:200]
    return str(out)[:200]


@router.post("/instances/{instance_id}/{name}/test", dependencies=_WRITE)
async def test_connection(instance_id: str, name: str, workspace: str = Depends(current_workspace)):
    inst = _inst(instance_id, workspace)
    return await _test(inst, name)


@router.post("/instances/{instance_id}/{name}/reload", dependencies=_WRITE)
async def reload_connection(instance_id: str, name: str, workspace: str = Depends(current_workspace)):
    inst = _inst(instance_id, workspace)
    st, out = await _call(inst, "POST", f"{CONN_PATH}/{name}/reload", {})
    if st != 200:
        raise HTTPException(status_code=502, detail=f"n8n answered HTTP {st} on reload {_err(out)}")
    data = n8n_session.unwrap(out)
    return {"reloaded": True, "secretsCount": data.get("secretsCount") if isinstance(data, dict) else None}


@router.delete("/instances/{instance_id}/{name}", dependencies=_WRITE)
async def delete_connection(instance_id: str, name: str, workspace: str = Depends(current_workspace)):
    inst = _inst(instance_id, workspace)
    st, out = await _call(inst, "DELETE", f"{CONN_PATH}/{name}")
    if st not in (200, 204, 404):
        raise HTTPException(status_code=502, detail=f"n8n answered HTTP {st} on delete {_err(out)}")
    audit.record("n8n.secret_provider.delete", instance_id=instance_id, name=name, existed=st != 404)
    return {"deleted": st != 404}
