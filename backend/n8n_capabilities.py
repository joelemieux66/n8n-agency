"""Per-instance n8n capability record: edition, key scopes, reachable licensed endpoints.

Read-only against n8n: every call is a GET on a read endpoint. Modules read `features` to pick the Community path
(AGD supplies the feature) or the licensed path (drive n8n's native feature
through the public API).
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from backend.config import get_instance_by_id, update_instance

logger = logging.getLogger(__name__)

# endpoint key -> (path, query params). One GET each; every status is tolerated.
ENDPOINTS: dict[str, tuple[str, Optional[dict]]] = {
    "projects": ("/api/v1/projects", {"limit": 1}),
    "variables": ("/api/v1/variables", {"limit": 1}),
    "insights_summary": ("/api/v1/insights/summary", None),
    "roles": ("/api/v1/roles", None),
    "log_streaming": ("/api/v1/settings/log-streaming/destinations", None),
    "settings_otel": ("/api/v1/settings/otel", None),
    "security_policy": ("/api/v1/settings/security-policy", None),
    "data_tables": ("/api/v1/data-tables", {"limit": 1}),
}

# Source control has no read route in the public API. It is read from the settings flag and the key scopes.
SOURCE_CONTROL_FLAG = "sourceControl"
SOURCE_CONTROL_SCOPE = "sourceControl:pull"

# endpoint key -> feature key
FEATURE_OF: dict[str, str] = {
    "projects": "projects",
    "variables": "variables",
    "insights_summary": "insights",
    "roles": "roles",
    "log_streaming": "log_streaming",
    "settings_otel": "otel_settings",
    "security_policy": "security_policy",
    "source_control": "source_control",
    "data_tables": "data_tables",
    "workflow_history": "workflow_history",
}

# Endpoints a licence unlocks; a 403 here on a licensed instance means a frozen key.
LICENSED_ENDPOINTS = frozenset(
    {
        "projects",
        "variables",
        "insights_summary",
        "roles",
        "log_streaming",
        "settings_otel",
        "security_policy",
        "workflow_history",
    }
)

# Response bodies never kept: otel settings carry exporterHeaders (a bearer).
BODYLESS_ENDPOINTS = frozenset({"settings_otel"})

FROZEN_KEY_NOTE = "key minted before licensing: scopes frozen; re-mint to reach enterprise endpoints"


def _present(status: Optional[int]) -> bool:
    return status == 200


def _source_control(settings_maps: list[dict], licensed: bool, scopes: list[str]) -> bool:
    """The key holds the pull scope and the settings flag is on. With no flag in any settings read, licensed decides."""
    if SOURCE_CONTROL_SCOPE not in scopes:
        return False
    for ent in settings_maps:
        if isinstance(ent.get(SOURCE_CONTROL_FLAG), bool):
            return ent[SOURCE_CONTROL_FLAG]
    return licensed


def _unwrap(body: Any) -> dict:
    """/rest/settings and /discover both wrap the payload in `data`."""
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        return body["data"]
    return body if isinstance(body, dict) else {}


def _empty_record() -> dict[str, Any]:
    return {
        "probed_at": datetime.now(timezone.utc).isoformat(),
        "version": None,
        "licensed": False,
        "sso": {"saml": False, "ldap": False, "oidc": False},
        "enterprise": {},
        "plan": None,
        "key_scopes": [],
        "endpoints": {k: None for k in FEATURE_OF},
        "features": {v: False for v in FEATURE_OF.values()},
        "notes": [],
    }


async def probe(inst: dict, client=None, session=None) -> dict[str, Any]:
    """Build the capability record for one stored instance. Never raises.

    `client` must expose `probe_get(inst, path, params, authed=, want_body=)`;
    defaults to the n8n proxy client. `session` must expose `has_login(inst)`
    and `rest(inst, method, path)`; defaults to the owner-session transport.
    """
    if client is None:
        from backend.modules.n8n_proxy import client as client_mod

        client = client_mod
    if session is None:
        from backend import n8n_session as session_mod

        session = session_mod
    rec = _empty_record()
    notes: list[str] = rec["notes"]

    # Edition signal: unauthenticated /rest/settings, no key needed.
    status, body = await client.probe_get(inst, "/rest/settings", authed=False)
    settings = _unwrap(body) if status == 200 else {}
    settings_maps: list[dict] = []
    if status == 200 and settings:
        ent = settings.get("enterprise") or {}
        settings_maps.append(ent)
        rec["sso"] = {k: bool(ent.get(k)) for k in ("saml", "ldap", "oidc")}
        rec["licensed"] = any(rec["sso"].values())
        ver = settings.get("versionCli")
        rec["version"] = str(ver) if ver else None
    else:
        notes.append(
            f"GET /rest/settings unreachable ({'HTTP ' + str(status) if status else 'no response'}); "
            "edition unknown, treated as Community"
        )

    # Owner session: the authenticated settings carry the full enterprise map and the version.
    if session.has_login(inst):
        try:
            status, body = await session.rest(inst, "GET", "/rest/settings")
        except Exception as e:  # login refused or unreachable: keep the anonymous read
            status, body = None, None
            notes.append(f"owner session unavailable ({e.__class__.__name__}); enterprise map not read")
        full = _unwrap(body) if status == 200 else {}
        if full:
            ent = full.get("enterprise") or {}
            settings_maps.insert(0, ent)
            rec["enterprise"] = {k: bool(v) for k, v in ent.items() if isinstance(v, (bool, int))}
            rec["sso"] = {k: bool(ent.get(k)) for k in ("saml", "ldap", "oidc")}
            rec["licensed"] = rec["licensed"] or any(rec["enterprise"].values())
            rec["plan"] = (full.get("license") or {}).get("planName") or None
            ver = full.get("versionCli")
            rec["version"] = str(ver) if ver else rec["version"]

    # Key scopes.
    status, body = await client.probe_get(inst, "/api/v1/discover")
    scopes = _unwrap(body).get("scopes") if status == 200 else None
    rec["key_scopes"] = [str(s) for s in scopes] if isinstance(scopes, list) else []

    # Endpoint fan-out, one GET each.
    keys = list(ENDPOINTS)
    results = await asyncio.gather(
        *(client.probe_get(inst, ENDPOINTS[k][0], ENDPOINTS[k][1], want_body=k not in BODYLESS_ENDPOINTS) for k in keys)
    )
    for k, (status, _body) in zip(keys, results):
        rec["endpoints"][k] = status

    # Workflow history needs a workflow id.
    status, body = await client.probe_get(inst, "/api/v1/workflows", {"limit": 1})
    wfs = (body or {}).get("data") if status == 200 and isinstance(body, dict) else None
    first_id = (wfs[0] or {}).get("id") if isinstance(wfs, list) and wfs else None
    if first_id:
        status, _ = await client.probe_get(
            inst,
            f"/api/v1/workflows/{first_id}/history",
            {"limit": 1},
            want_body=False,
        )
        rec["endpoints"]["workflow_history"] = status
    else:
        notes.append("workflow history not probed: instance has no workflows")

    for k, feat in FEATURE_OF.items():
        rec["features"][feat] = _present(rec["endpoints"].get(k))
    rec["features"]["source_control"] = _source_control(settings_maps, rec["licensed"], rec["key_scopes"])

    if rec["licensed"]:
        frozen = sorted(k for k in LICENSED_ENDPOINTS if rec["endpoints"].get(k) == 403)
        if frozen:
            notes.append(f"{FROZEN_KEY_NOTE} ({', '.join(frozen)})")
    return rec


async def refresh_capabilities(instance_id: str) -> Optional[dict[str, Any]]:
    """Probe one instance and persist the record on it. None when the id is unknown."""
    inst = get_instance_by_id(instance_id)
    if not inst:
        return None
    rec = await probe(inst)
    update_instance(instance_id, {"capabilities": rec})
    return rec


def feature_available(inst: dict, feature: str) -> Optional[bool]:
    """True/False from the stored record; None when the instance was never probed."""
    caps = inst.get("capabilities") if isinstance(inst, dict) else None
    if not isinstance(caps, dict):
        return None
    return bool((caps.get("features") or {}).get(feature))


def unavailable_reason(inst: dict, feature: str) -> str:
    """Why a feature is off on this instance, read from the stored record."""
    caps = inst.get("capabilities") or {}
    for note in caps.get("notes") or []:
        if note.startswith(FROZEN_KEY_NOTE):
            return "This instance is licensed but its API key predates the license; mint a new key and refresh."
    if caps.get("licensed"):
        status = (caps.get("endpoints") or {}).get(feature)
        return f"{feature} did not answer on this instance (HTTP {status})."
    return "This n8n is Community edition, or its license does not include this feature."
