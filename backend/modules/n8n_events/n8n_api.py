"""Per-instance calls to n8n's log-streaming public API (2.37+)."""

import logging
from typing import Any

import httpx

from backend.config import decrypt_value
from backend.modules.n8n_proxy.client import _verify
from backend.net import guarded_client

logger = logging.getLogger(__name__)
TIMEOUT = 15.0
DEST_PATH = "/api/v1/settings/log-streaming/destinations"


def _conn(inst: dict) -> tuple[str, dict[str, str]]:
    url = decrypt_value(inst.get("url", "")).rstrip("/")
    key = decrypt_value(inst.get("api_key", ""))
    return url, {"X-N8N-API-KEY": key, "Content-Type": "application/json", "Accept": "application/json"}


async def probe(inst: dict) -> dict[str, Any]:
    """Whether this instance can push events. 200 on event-types means licensed + scoped key."""
    url, headers = _conn(inst)
    try:
        async with guarded_client(timeout=TIMEOUT, verify=_verify()) as c:
            resp = await c.get(f"{url}/api/v1/settings/log-streaming/event-types", headers=headers)
    except httpx.RequestError as e:
        return {"available": False, "reason": f"n8n unreachable: {e.__class__.__name__}"}
    if resp.status_code == 200:
        body = resp.json()
        types = body.get("data", body) if isinstance(body, dict) else body
        return {"available": True, "reason": "", "event_types": types if isinstance(types, list) else []}
    if resp.status_code == 403:
        return {
            "available": False,
            "reason": (
                "Log streaming is not licensed on this instance, or its API key predates the license "
                "(n8n freezes key scopes at mint; mint a new key)."
            ),
        }
    if resp.status_code == 401:
        return {"available": False, "reason": "n8n rejected the API key."}
    if resp.status_code == 404:
        return {"available": False, "reason": "This n8n version has no log-streaming API (needs 2.37+)."}
    return {"available": False, "reason": f"HTTP {resp.status_code} from n8n."}


async def create_destination(inst: dict, ingest_url: str, token: str, groups: list[str], label: str) -> dict:
    """Register a webhook destination that POSTs each event to AGD with a bearer."""
    url, headers = _conn(inst)
    body = {
        "type": "webhook",
        "label": label,
        "enabled": True,
        "url": ingest_url,
        "method": "POST",
        "sendHeaders": True,
        "specifyHeaders": "keypair",
        "headerParameters": {"parameters": [{"name": "Authorization", "value": f"Bearer {token}"}]},
        "anonymizeAuditMessages": False,
        "subscribedEvents": list(groups),
    }
    async with guarded_client(timeout=TIMEOUT, verify=_verify()) as c:
        resp = await c.post(f"{url}{DEST_PATH}", headers=headers, json=body)
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    out = resp.json()
    return out.get("data", out) if isinstance(out, dict) else {}


async def delete_destination(inst: dict, destination_id: str) -> bool:
    url, headers = _conn(inst)
    try:
        async with guarded_client(timeout=TIMEOUT, verify=_verify()) as c:
            resp = await c.delete(f"{url}{DEST_PATH}/{destination_id}", headers=headers)
    except httpx.RequestError as e:
        logger.warning("n8n destination delete failed for %s: %s", destination_id, e)
        return False
    return resp.status_code in (200, 204, 404)


async def list_destinations(inst: dict) -> list[dict]:
    url, headers = _conn(inst)
    async with guarded_client(timeout=TIMEOUT, verify=_verify()) as c:
        resp = await c.get(f"{url}{DEST_PATH}", headers=headers)
    if resp.status_code != 200:
        return []
    out = resp.json()
    data = out.get("data", out) if isinstance(out, dict) else out
    return data if isinstance(data, list) else []
