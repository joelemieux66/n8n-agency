"""Mint a scoped n8n API key for AGD over the owner session (n8n freezes key scopes at mint).

The scope list is the union AGD's modules need, intersected with what the
instance offers (`GET /rest/api-keys/scopes` depends on licence and version).
The raw key is stored encrypted on the instance and never returned or logged.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from backend import n8n_capabilities, n8n_session
from backend.config import get_instance_by_id, update_instance

logger = logging.getLogger(__name__)
KEYS_PATH = "/rest/api-keys"
DEFAULT_LABEL = "n8n Agency"

# What AGD Enterprise drives through the public API. Anything absent on the instance is skipped.
AGD_KEY_SCOPES = (
    "workflow:list",
    "workflow:read",
    "workflow:create",
    "workflow:update",
    "workflow:delete",
    "workflow:activate",
    "workflow:deactivate",
    "workflow:move",
    "workflow:export",
    "workflow:import",
    "workflowTags:list",
    "workflowTags:update",
    "tag:list",
    "tag:read",
    "tag:create",
    "tag:update",
    "execution:list",
    "execution:read",
    "execution:delete",
    "execution:retry",
    "execution:stop",
    "executionTags:list",
    "executionTags:update",
    "credential:list",
    "credential:read",
    "credential:create",
    "credential:update",
    "credential:delete",
    "credential:move",
    "user:list",
    "user:read",
    "project:list",
    "project:create",
    "project:update",
    "project:delete",
    "project:manageMembers",
    "project:export",
    "folder:list",
    "folder:read",
    "folder:create",
    "folder:update",
    "variable:list",
    "variable:create",
    "variable:update",
    "variable:delete",
    "dataTable:list",
    "dataTable:read",
    "dataTableColumn:read",
    "dataTableRow:read",
    "insights:read",
    "securityAudit:generate",
    "otel:manage",
    "securitySettings:manage",
    "eventBusDestination:list",
    "eventBusDestination:read",
    "eventBusDestination:create",
    "eventBusDestination:update",
    "eventBusDestination:delete",
    "eventBusDestination:test",
    "sourceControl:pull",
    "role:list",
    "role:read",
    "oidc:manage",
    "saml:manage",
    "ldap:manage",
    "roleMappingRule:list",
    "roleMappingRule:create",
    "roleMappingRule:update",
    "roleMappingRule:delete",
    "gitConnection:list",
    "gitConnection:read",
    "communityPackage:list",
    "testRun:list",
    "testRun:read",
)


async def available_scopes(inst: dict) -> list[str]:
    st, body = await n8n_session.rest(inst, "GET", f"{KEYS_PATH}/scopes")
    data = n8n_session.unwrap(body) if st == 200 else []
    return [str(s) for s in data] if isinstance(data, list) else []


async def list_keys(inst: dict) -> list[dict]:
    st, body = await n8n_session.rest(inst, "GET", KEYS_PATH)
    data = n8n_session.unwrap(body) if st == 200 else {}
    items = data.get("items") if isinstance(data, dict) else data
    return [i for i in (items or []) if isinstance(i, dict)]


async def mint(inst: dict, label: str = DEFAULT_LABEL, expires_days: Optional[int] = None) -> dict[str, Any]:
    """Create the key on n8n. Returns {raw, id, label, scopes, skipped}; raises on refusal."""
    offered = set(await available_scopes(inst))
    scopes = [s for s in AGD_KEY_SCOPES if s in offered]
    skipped = [s for s in AGD_KEY_SCOPES if s not in offered]
    if not scopes:
        raise n8n_session.SessionUnavailable("n8n offered no API key scopes to this login")
    expires_at = None
    if expires_days and expires_days > 0:
        expires_at = int((datetime.now(timezone.utc) + timedelta(days=expires_days)).timestamp())
    st, body = await n8n_session.rest(
        inst, "POST", KEYS_PATH, json={"label": label, "expiresAt": expires_at, "scopes": scopes}
    )
    if st >= 400 and "already an entry" in str(body):
        # n8n keeps labels unique; the previous AGD key is deleted only after this one exists
        label = f"{label} {datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
        st, body = await n8n_session.rest(
            inst, "POST", KEYS_PATH, json={"label": label, "expiresAt": expires_at, "scopes": scopes}
        )
    data = n8n_session.unwrap(body) if st in (200, 201) else None
    raw = (data or {}).get("rawApiKey") if isinstance(data, dict) else None
    if not raw:
        detail = body.get("message") if isinstance(body, dict) else str(body)[:120]
        raise RuntimeError(f"n8n refused the API key: HTTP {st} {detail}")
    return {"raw": raw, "id": str(data.get("id") or ""), "label": label, "scopes": scopes, "skipped": skipped}


async def install(instance_id: str, label: str = DEFAULT_LABEL, expires_days: Optional[int] = None) -> dict[str, Any]:
    """Mint, store as the instance key, retire the key AGD minted before, re-probe capabilities."""
    inst = get_instance_by_id(instance_id)
    if not inst:
        raise KeyError(instance_id)
    previous = inst.get("agd_key_id") or ""
    minted = await mint(inst, label, expires_days)
    label = minted["label"]
    update_instance(instance_id, {"api_key": minted["raw"], "agd_key_id": minted["id"], "agd_key_label": label})
    if previous and previous != minted["id"]:
        st, _ = await n8n_session.rest(inst, "DELETE", f"{KEYS_PATH}/{previous}")
        if st not in (200, 204, 404):
            logger.warning("previous AGD key %s on %s not deleted: HTTP %s", previous, inst.get("name"), st)
    caps = await n8n_capabilities.refresh_capabilities(instance_id)
    raw = minted["raw"]
    return {
        "key_id": minted["id"],
        "label": label,
        "key_hint": raw[:4] + "..." + raw[-3:],
        "scopes": len(minted["scopes"]),
        "skipped": minted["skipped"],
        "capabilities": caps,
    }
