"""Agent-vault management routes (upstream Go binary at :14321).

Route map
─────────
GET  /api/vault/status                 — health + initialized state
POST /api/vault/bootstrap              — first-boot: register owner account + push default services
POST /api/vault/refs                   — Mirror to Vault: resolve secret → upsert credential
GET  /api/vault/services               — list service definitions
POST /api/vault/services               — upsert service definition
DELETE /api/vault/services/{host}      — delete service by host
GET  /api/vault/credentials            — list credential metadata (values never returned)
GET  /api/vault/audit                  — tail request log
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.roles import require_install_admin

from . import client as vault

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/vault", tags=["vault"], dependencies=[Depends(require_install_admin)])


# ── Status ────────────────────────────────────────────────────────────────────


@router.get("/status")
async def vault_status():
    """Check if the Go agent-vault sidecar is reachable and initialized."""
    vc = vault.get_vault_client()
    reachable = await vc.health()
    if not reachable:
        return {
            "reachable": False,
            "url": vc._admin_url,
            "bootstrapped": False,
            "initialized": False,
        }

    try:
        vault_status_data = await vc.status()
    except Exception:
        vault_status_data = {}

    initialized = vault_status_data.get("initialized", False)
    # AGD considers the vault "bootstrapped" when it's initialized AND we have
    # stored credentials to authenticate with.
    bootstrapped = initialized and vault.VAULT_ADMIN_CREDS_FILE.exists()

    return {
        "reachable": True,
        "url": vc._admin_url,
        "initialized": initialized,
        "bootstrapped": bootstrapped,
    }


# ── Bootstrap ─────────────────────────────────────────────────────────────────


class _BootstrapRequest(BaseModel):
    password: str


@router.post("/bootstrap")
async def bootstrap_vault(body: _BootstrapRequest):
    """First-boot: register AGD's owner account on the vault, then push default services.

    AGD manages the vault owner email internally. The operator only supplies a password.
    Safe to call again after credential loss — falls back to login if already initialized.
    """
    vc = vault.get_vault_client()
    if not await vc.health():
        raise HTTPException(status_code=503, detail="vault_unreachable")

    try:
        await vc.bootstrap(body.password)
    except vault.VaultUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"bootstrap_failed: {exc}")

    # Push the default service registry (anthropic, openai, ollama, qdrant).
    try:
        await _push_default_services(vc)
    except Exception as exc:
        logger.warning("bootstrap: default service push failed (non-fatal): %s", exc)

    return {"ok": True, "message": "Vault bootstrapped successfully."}


async def _push_default_services(vc: vault.VaultClient) -> None:
    """Push the initial service definitions after bootstrap."""
    defaults = [
        vault.ServiceSpec(
            host="api.anthropic.com",
            # Anthropic authenticates with x-api-key and requires anthropic-version;
            # the proxy forwards only an allowlist of client headers, so both are set here.
            auth=vault.ServiceAuth(
                type="custom",
                headers={"x-api-key": "{{ANTHROPIC_API_KEY}}", "anthropic-version": "2023-06-01"},
            ),
            description="Anthropic Claude API",
        ),
        vault.ServiceSpec(
            host="api.openai.com",
            auth=vault.ServiceAuth(type="bearer", token="OPENAI_API_KEY"),
            description="OpenAI API",
        ),
        vault.ServiceSpec(
            host="openrouter.ai",
            auth=vault.ServiceAuth(type="bearer", token="OPENROUTER_API_KEY"),
            description="OpenRouter",
        ),
        vault.ServiceSpec(
            host="*.ollama.ai",
            auth=vault.ServiceAuth(type="passthrough"),
            description="Ollama local models",
        ),
        vault.ServiceSpec(
            host="*.qdrant.io",
            auth=vault.ServiceAuth(type="api-key", key="QDRANT_API_KEY"),
            description="Qdrant Cloud",
        ),
    ]
    for svc in defaults:
        try:
            await vc.upsert_service(svc)
        except Exception as exc:
            logger.warning("bootstrap: failed to upsert service %s: %s", svc.host, exc)


# ── Mirror to Vault ───────────────────────────────────────────────────────────


class _RefsRequest(BaseModel):
    name: str                  # secret name (without leading $)
    source_backend: str = "local"   # "local" | "infisical"


@router.post("/refs")
async def mirror_to_vault(body: _RefsRequest):
    """Resolve a secret from Local Store or Infisical and push to Vault as a credential.

    The resolved value is sent to POST /v1/credentials and stored AES-256-GCM
    encrypted inside Vault's backing store. AGD retains its own copy in the source
    backend; this creates a second encrypted copy that Vault's egress proxy uses at
    runtime so agent subprocesses never hold the raw key.
    """
    vc = vault.get_vault_client()
    if not await vc.health():
        raise HTTPException(status_code=503, detail="vault_unreachable")

    secret_name = body.name.lstrip("$")

    if body.source_backend == "infisical":
        value = await _resolve_infisical(secret_name)
    else:
        value = _resolve_local(secret_name)

    if not value:
        raise HTTPException(
            status_code=404,
            detail=f"secret_not_found: {secret_name!r} not found in {body.source_backend}",
        )

    try:
        await vc.upsert_credential(secret_name, value)
    except vault.VaultUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except vault.VaultAdminAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"vault_write_failed: {exc}")

    logger.info("mirror_to_vault: pushed %s from %s", secret_name, body.source_backend)
    return {"ok": True, "name": secret_name, "source": body.source_backend}


def _resolve_local(name: str) -> str:
    """Return the plaintext value of a Local Store secret. Empty string if missing."""
    from backend.config import _resolve_secret_ref
    val = _resolve_secret_ref(name)
    if val == name or val == f"{name}":
        return ""
    return val


async def _resolve_infisical(name: str) -> str:
    """Return the plaintext value of an Infisical secret. Empty string if missing."""
    try:
        from backend.modules.admin import infisical_client as inf
        secrets = await inf.list_secrets()
        for s in secrets:
            if s.get("secretKey") == name or s.get("name") == name:
                return s.get("secretValue") or s.get("value") or ""
    except Exception as exc:
        logger.warning("mirror_to_vault: infisical lookup failed: %s", exc)
    return ""


# ── Services ──────────────────────────────────────────────────────────────────


@router.get("/services")
async def list_services():
    """List service definitions from the vault."""
    vc = vault.get_vault_client()
    try:
        services = await vc.list_services()
        return {"services": [s.model_dump(exclude_none=True) for s in services]}
    except vault.VaultUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except vault.VaultAdminAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


class _ServiceAuthRequest(BaseModel):
    type: str
    token: str | None = None
    username: str | None = None
    password: str | None = None
    key: str | None = None
    header: str | None = None
    prefix: str | None = None
    headers: dict[str, str] | None = None


class _ServiceRequest(BaseModel):
    host: str
    auth: _ServiceAuthRequest
    description: str | None = None
    enabled: bool | None = None


@router.post("/services")
async def upsert_service(body: _ServiceRequest):
    """Create or update a service definition in the vault."""
    vc = vault.get_vault_client()
    try:
        spec = vault.ServiceSpec(
            host=body.host,
            auth=vault.ServiceAuth(**body.auth.model_dump(exclude_none=True)),
            description=body.description,
            enabled=body.enabled,
        )
        await vc.upsert_service(spec)
        return {"ok": True}
    except vault.VaultUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except vault.VaultAdminAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.delete("/services/{host:path}")
async def delete_service(host: str):
    """Remove a service definition from the vault."""
    vc = vault.get_vault_client()
    try:
        await vc.delete_service(host)
        return {"ok": True}
    except vault.VaultUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except vault.VaultAdminAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# ── Credentials ───────────────────────────────────────────────────────────────


@router.get("/credentials")
async def list_all_credentials():
    """List credential key names from the vault (values never returned)."""
    vc = vault.get_vault_client()
    try:
        creds = await vc.list_credentials()
        return {"credentials": [c.model_dump() for c in creds]}
    except vault.VaultUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except vault.VaultAdminAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# ── Audit ─────────────────────────────────────────────────────────────────────


@router.get("/audit")
async def audit_log(limit: int = 50, after: int | None = None):
    """Tail the vault request log (values never included)."""
    vc = vault.get_vault_client()
    try:
        entries = await vc.audit_tail(limit=limit, after=after)
        return {"entries": [e.model_dump() for e in entries]}
    except vault.VaultUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except vault.VaultAdminAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
