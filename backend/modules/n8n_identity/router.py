"""Identity on a licensed n8n: OIDC and SAML login config plus MFA enforcement, over the owner session.

Secrets never come back: the OIDC client secret is write-only and may be a
`$NAME` reference into the AGD secrets store.
"""

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend import audit, features, n8n_session
from backend.auth_gate import require_role, require_trusted_request
from backend.config import get_instance_by_id, resolve_ref
from backend.roles import authorize_secret_references
from backend.workspaces import current_workspace, in_scope

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/n8n/identity", tags=["n8n-identity"])
_READ = [Depends(require_trusted_request), Depends(require_role("viewer"))]
_WRITE = [Depends(require_trusted_request), Depends(require_role("admin"))]

OIDC_PATH = "/rest/sso/oidc/config"
SAML_PATH = "/rest/sso/saml/config"
MFA_PATH = "/rest/mfa/enforce-mfa"
OIDC_PUBLIC = (
    "clientId",
    "discoveryEndpoint",
    "loginEnabled",
    "prompt",
    "additionalScopes",
    "rpInitiatedLogoutEnabled",
)
SAML_PUBLIC = ("loginEnabled", "loginLabel", "metadataUrl", "entityID", "returnUrl", "loginBinding", "acsBinding")


class OidcRequest(BaseModel):
    clientId: str
    clientSecret: Optional[str] = None  # blank keeps the stored secret
    discoveryEndpoint: str
    loginEnabled: bool = False
    prompt: str = "select_account"
    additionalScopes: str = ""
    rpInitiatedLogoutEnabled: bool = False


class SamlRequest(BaseModel):
    metadataUrl: Optional[str] = None
    metadata: Optional[str] = None
    loginLabel: str = ""
    loginEnabled: bool = False
    ignoreSSL: bool = False


class MfaRequest(BaseModel):
    enforced: bool


def _inst(instance_id: str, workspace: str) -> dict:
    inst = get_instance_by_id(instance_id)
    if not inst or not in_scope(instance_id, workspace):
        raise HTTPException(status_code=404, detail="Instance not found")
    return inst


def _availability(inst: dict) -> tuple[bool, str]:
    if not n8n_session.has_login(inst):
        return False, "No n8n owner login stored for this instance (edit the instance and add one)."
    ent = (inst.get("capabilities") or {}).get("enterprise") or {}
    if ent and not (ent.get("oidc") or ent.get("saml") or ent.get("ldap")):
        return False, "SSO is not licensed on this instance."
    return True, ""


async def _call(inst: dict, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    try:
        return await n8n_session.rest(inst, method, path, json=body)
    except n8n_session.SessionUnavailable as e:
        raise HTTPException(status_code=409, detail=str(e))


def _err(out: Any) -> str:
    if isinstance(out, dict):
        return str(out.get("message") or out.get("error") or "")[:200]
    return str(out)[:200]


def _pick(d: Any, keys: tuple) -> dict:
    d = d if isinstance(d, dict) else {}
    return {k: d.get(k) for k in keys}


@router.get("/instances/{instance_id}", dependencies=_READ)
async def get_identity(instance_id: str, workspace: str = Depends(current_workspace)):
    """SSO state, OIDC and SAML config (no secrets), MFA state, and the URLs an IdP needs."""
    inst = _inst(instance_id, workspace)
    available, reason = _availability(inst)
    out: dict[str, Any] = {"instance_id": instance_id, "available": available, "reason": reason}
    if not available:
        return out
    st, body = await _call(inst, "GET", "/rest/settings")
    settings = n8n_session.unwrap(body) if st == 200 else {}
    sso = settings.get("sso") or {}
    out["urls"] = {
        "login": (sso.get("oidc") or {}).get("loginUrl", ""),
        "callback": (sso.get("oidc") or {}).get("callbackUrl", ""),
    }
    out["managed_by_env"] = bool(sso.get("managedByEnv"))
    out["mfa"] = _pick(settings.get("mfa"), ("enabled", "enforced"))
    st, body = await _call(inst, "GET", OIDC_PATH)
    if st == 200:
        data = n8n_session.unwrap(body)
        out["oidc"] = {**_pick(data, OIDC_PUBLIC), "has_secret": bool((data or {}).get("clientSecret"))}
    elif st == 403:
        out.update(available=False, reason="n8n refused the SSO settings API (feature not licensed on this instance).")
        return out
    else:
        out["oidc"] = None
    st, body = await _call(inst, "GET", SAML_PATH)
    if st == 200:
        data = n8n_session.unwrap(body)
        out["saml"] = {**_pick(data, SAML_PUBLIC), "has_metadata": bool((data or {}).get("metadata"))}
    else:
        out["saml"] = None
    return out


@router.put("/instances/{instance_id}/oidc", dependencies=_WRITE)
async def save_oidc(instance_id: str, req: OidcRequest, request: Request,
                    workspace: str = Depends(current_workspace)):
    """Save the OIDC config. n8n validates the discovery endpoint on save."""
    features.require("sso_ldap")
    inst = _inst(instance_id, workspace)
    await authorize_secret_references(request, req.clientSecret)
    available, reason = _availability(inst)
    if not available:
        raise HTTPException(status_code=409, detail=reason)
    if not req.discoveryEndpoint.startswith("https://"):
        raise HTTPException(status_code=400, detail="discoveryEndpoint must be an https URL")
    body = req.model_dump()
    secret = (req.clientSecret or "").strip()
    if secret.startswith("$"):
        resolved = resolve_ref(secret)
        if resolved == secret:
            raise HTTPException(status_code=400, detail=f"Secret reference {secret} is not in the AGD store")
        secret = resolved
    if secret:
        body["clientSecret"] = secret
    else:
        # keep the stored secret: n8n returns it on GET, so echo it back rather than blank it
        st, current = await _call(inst, "GET", OIDC_PATH)
        stored = (n8n_session.unwrap(current) or {}).get("clientSecret") if st == 200 else ""
        if not stored:
            raise HTTPException(status_code=400, detail="clientSecret is required the first time")
        body["clientSecret"] = stored
    st, out = await _call(inst, "POST", OIDC_PATH, body)
    if st not in (200, 201):
        raise HTTPException(status_code=502, detail=f"n8n refused the OIDC config: HTTP {st} {_err(out)}")
    audit.record(
        "n8n.identity.oidc", instance_id=instance_id, login_enabled=req.loginEnabled, discovery=req.discoveryEndpoint
    )
    return {"oidc": {**_pick(n8n_session.unwrap(out), OIDC_PUBLIC), "has_secret": True}}


@router.put("/instances/{instance_id}/saml", dependencies=_WRITE)
async def save_saml(instance_id: str, req: SamlRequest, workspace: str = Depends(current_workspace)):
    """Save the SAML config from a metadata URL or XML, then set the login toggle."""
    features.require("sso_ldap")
    inst = _inst(instance_id, workspace)
    available, reason = _availability(inst)
    if not available:
        raise HTTPException(status_code=409, detail=reason)
    if not (req.metadataUrl or req.metadata):
        raise HTTPException(status_code=400, detail="metadataUrl or metadata is required")
    body = {"loginLabel": req.loginLabel, "loginEnabled": req.loginEnabled, "ignoreSSL": req.ignoreSSL}
    if req.metadataUrl:
        body["metadataUrl"] = req.metadataUrl
    else:
        body["metadata"] = req.metadata
    st, out = await _call(inst, "POST", SAML_PATH, body)
    if st not in (200, 201):
        raise HTTPException(status_code=502, detail=f"n8n refused the SAML config: HTTP {st} {_err(out)}")
    st, out2 = await _call(inst, "POST", f"{SAML_PATH}/toggle", {"loginEnabled": req.loginEnabled})
    if st not in (200, 201, 204):
        raise HTTPException(status_code=502, detail=f"SAML saved but the login toggle failed: HTTP {st} {_err(out2)}")
    audit.record("n8n.identity.saml", instance_id=instance_id, login_enabled=req.loginEnabled)
    data = n8n_session.unwrap(out)
    return {"saml": {**_pick(data, SAML_PUBLIC), "has_metadata": bool((data or {}).get("metadata"))}}


@router.post("/instances/{instance_id}/saml/test", dependencies=_WRITE)
async def test_saml(instance_id: str, workspace: str = Depends(current_workspace)):
    """n8n's own SAML test: returns the IdP redirect it would send a browser to."""
    inst = _inst(instance_id, workspace)
    st, out = await _call(inst, "GET", f"{SAML_PATH}/test")
    if st != 200:
        raise HTTPException(status_code=502, detail=f"n8n answered HTTP {st} on the SAML test {_err(out)}")
    return {"redirect": n8n_session.unwrap(out)}


@router.put("/instances/{instance_id}/mfa", dependencies=_WRITE)
async def set_mfa(instance_id: str, req: MfaRequest, workspace: str = Depends(current_workspace)):
    """Enforce (or stop enforcing) MFA for every user on the instance."""
    features.require("sso_ldap")
    inst = _inst(instance_id, workspace)
    available, reason = _availability(inst)
    if not available:
        raise HTTPException(status_code=409, detail=reason)
    st, out = await _call(inst, "POST", MFA_PATH, {"enforce": req.enforced})
    if st not in (200, 201, 204):
        raise HTTPException(status_code=502, detail=f"n8n refused the MFA change: HTTP {st} {_err(out)}")
    audit.record("n8n.identity.mfa", instance_id=instance_id, enforced=req.enforced)
    return {"mfa": {"enforced": req.enforced}}
