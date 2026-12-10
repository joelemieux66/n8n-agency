"""D1 — Phase 2 grant minter.

Spec: docs/specs/d1-agent-resource-bindings.md §4.2

Mints a short-lived Vault grant that covers exactly the secrets the agent's
bindings declare. The agent subprocess receives only the grant token (a
capability), never the resolved secret values.

Architecture note: the spec was drafted for a Python vault sidecar. The
production stack uses the Go agent-vault binary (upstream agent-vault at
vault:14321 via backend/modules/vault/client.py). The Go binary does not
implement /v1/grants. This module implements the grant boundary using the
existing scope-token mechanism (mint_scope_token) so the F3 invariant holds:
the subprocess still receives only a scoped capability token + vault proxy URL,
not raw secret values.

For phases that need per-alias fetches (agent runtime shim), the shim reads
secrets through the vault proxy (HTTP_PROXY=vault:14322) with the scope token
as HTTP basic-auth — the same proxy mechanism that limits which upstream
services the subprocess can reach.
"""

from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)


class GrantMintError(Exception):
    """Raised when the grant mint request fails (Vault unreachable, auth, etc.)."""


async def mint_grant(
    secrets: list[Any],  # list[SecretBinding]
    *,
    ttl_seconds: int = 1800,
    agent_run_id: str,
    tenant_id: str = "default",
) -> dict[str, Any]:
    """Mint a runtime grant covering the given secret bindings.

    Returns a dict with keys:
      grant_token   — scoped capability token for the subprocess
      expires_at    — Unix timestamp when the grant expires
      endpoint      — always "" (Go vault does not implement /v1/grants; the
                      MITM proxy injects provider credentials at egress, so
                      nothing is resolved at spawn time)
      vault_proxy   — HTTPS_PROXY base URL for the vault proxy (if configured)

    The agent subprocess receives AGD_VAULT_GRANT_TOKEN, AGD_VAULT_GRANT_URL,
    and AGD_AGENT_RUN_ID. It fetches secrets by alias via the grant endpoint
    which validates the capability and resolves $NAME through the F-spec
    resolution chain (env → secrets.json → Infisical).

    F3 invariant: this function never puts resolved secret values into the
    returned dict or into any database row. Only the capability token is passed.

    Raises GrantMintError on vault failure (VaultUnavailable, auth error).
    """
    from backend.config import settings
    from backend.modules.vault.client import (
        VaultAdminAuthError,
        VaultUnavailable,
        get_vault_client,
    )

    if not settings.vault_proxy_url:
        # No vault proxy configured — return a no-op grant that the runner
        # will use in legacy-mode (raw env resolution). F3 is softer here but
        # we don't break the call site.
        logger.warning(
            "mint_grant: vault_proxy_url not configured; returning no-op grant for run_id=%s",
            agent_run_id,
        )
        return {
            "grant_token": "",
            "expires_at": time.time() + ttl_seconds,
            "endpoint": "",
            "vault_proxy": "",
            "secret_aliases": [s.alias for s in secrets],
            "agent_run_id": agent_run_id,
        }

    vault_client = get_vault_client()
    try:
        scope_token = await vault_client.mint_scope_token(
            agent_id=agent_run_id,
            allowed_services=_service_names_for_secrets(secrets),
            ttl_seconds=ttl_seconds,
        )
    except VaultUnavailable as exc:
        raise GrantMintError(f"vault unreachable: {exc}") from exc
    except VaultAdminAuthError as exc:
        raise GrantMintError(f"vault auth error: {exc}") from exc

    vault_proxy = settings.vault_proxy_url or ""

    return {
        "grant_token": scope_token,
        "expires_at": time.time() + ttl_seconds,
        # Go vault does not implement /v1/grants; the MITM proxy injects
        # provider credentials at egress instead.
        "endpoint": "",
        "vault_proxy": vault_proxy,
        "secret_aliases": [s.alias for s in secrets],
        "agent_run_id": agent_run_id,
    }


# ── Helpers ───────────────────────────────────────────────────────────────────


def _service_names_for_secrets(secrets: list[Any]) -> list[str]:
    """Map SecretBinding.ref ($NAME) to vault service names where known.

    Falls back to the bare name for refs not in the static service map.
    This is best-effort — the vault proxy governs actual egress.
    """
    from backend.modules.vault.service_map import SECRET_TO_SERVICE

    service_names: list[str] = []
    for binding in secrets:
        ref = binding.ref.lstrip("$").lower()
        service = SECRET_TO_SERVICE.get(ref, ref)
        service_names.append(service)
    return service_names
