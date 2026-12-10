"""Per-instance n8n browser-session transport for the /rest surfaces the public API lacks.

Logs in with the stored owner credentials (`POST /rest/login`), keeps the
`n8n-auth` cookie per instance, and re-logs in once on 401. Read/write is
limited to settings-type surfaces: workflow writes are refused here because
/rest edits land as drafts, never in the runtime.
"""

import logging
import os
from typing import Any, Optional

import httpx

from backend.config import decrypt_value
from backend.net import guarded_client

logger = logging.getLogger(__name__)
TIMEOUT = 20.0
_cookies: dict[tuple[str, str], str] = {}  # (instance ID, destination URL) -> Cookie header

# Paths a session must never mutate (draft-only edits, credential bodies).
_WRITE_DENY = ("/rest/workflows", "/rest/credentials", "/rest/executions")


def _verify() -> bool:
    """Same AGD_TLS_VERIFY switch as the public-API client (kept local to avoid an import cycle)."""
    return os.environ.get("AGD_TLS_VERIFY", "true").strip().lower() not in ("0", "false", "no", "off")


class SessionUnavailable(Exception):
    """No owner login stored, or n8n refused it."""


class SessionMisuse(Exception):
    """A write to a surface the session transport must not touch."""


def has_login(inst: dict) -> bool:
    return bool(inst.get("owner_email") and inst.get("owner_password"))


def _base(inst: dict) -> str:
    return decrypt_value(inst.get("url", "")).rstrip("/")


def forget(instance_id: str) -> None:
    for key in list(_cookies):
        if key[0] == instance_id:
            del _cookies[key]


async def _login(inst: dict, client: httpx.AsyncClient) -> None:
    body = {
        "emailOrLdapLoginId": inst.get("owner_email", ""),
        "password": decrypt_value(inst.get("owner_password", "")),
    }
    resp = await client.post(f"{_base(inst)}/rest/login", json=body)
    if resp.status_code != 200:
        raise SessionUnavailable(f"n8n login failed for {inst.get('name', inst.get('id'))}: HTTP {resp.status_code}")
    # Sent as an explicit header: n8n marks the cookie Secure, and a jar would drop it over plain http.
    pairs = [f"{k}={v}" for k, v in resp.cookies.items()]
    if not pairs:
        raise SessionUnavailable(f"n8n login for {inst.get('name', inst.get('id'))} set no cookie")
    _cookies[inst["id"], _base(inst)] = "; ".join(pairs)


async def rest(
    inst: dict,
    method: str,
    path: str,
    json: Any = None,
    params: Optional[dict] = None,
) -> tuple[int, Any]:
    """One /rest call as the instance owner. Returns (status, parsed body or text)."""
    method = method.upper()
    if method != "GET" and path.startswith(_WRITE_DENY):
        raise SessionMisuse(f"{method} {path} is not allowed over the session transport")
    if not has_login(inst):
        raise SessionUnavailable(f"no owner login stored for {inst.get('name', inst.get('id'))}")
    headers = {"Accept": "application/json", "User-Agent": "n8n-agency"}
    async with guarded_client(timeout=TIMEOUT, verify=_verify()) as client:
        for attempt in (1, 2):
            if (inst["id"], _base(inst)) not in _cookies:
                await _login(inst, client)
            resp = await client.request(
                method,
                f"{_base(inst)}{path}",
                json=json,
                params=params,
                headers={**headers, "Cookie": _cookies[inst["id"], _base(inst)]},
            )
            if resp.status_code == 401 and attempt == 1:
                forget(inst["id"])
                continue
            break
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, resp.text


def unwrap(body: Any) -> Any:
    """/rest responses wrap the payload in `data`."""
    return body.get("data", body) if isinstance(body, dict) else body


async def logout(inst: dict) -> None:
    if (inst["id"], _base(inst)) not in _cookies:
        return
    try:
        async with guarded_client(timeout=TIMEOUT, verify=_verify()) as client:
            await client.post(f"{_base(inst)}/rest/logout", headers={"Cookie": _cookies[inst["id"], _base(inst)]})
    except httpx.HTTPError:
        pass
    forget(inst["id"])
