"""agd_runtime.secrets — per-alias secret fetch via the Vault grant.

Spec: docs/specs/d1-agent-resource-bindings.md §9.3

The agent subprocess holds AGD_VAULT_GRANT_TOKEN + AGD_VAULT_GRANT_URL in
its environment. To fetch a secret value the agent calls:

    from agd_runtime import agd
    value = await agd.secrets.get("SLACK_TOKEN")

This module GETs $AGD_VAULT_GRANT_URL with:
  - query param  alias=SLACK_TOKEN
  - header       Authorization: Bearer $AGD_VAULT_GRANT_TOKEN

Vault validates the grant token (capability, not the secret itself), asserts
the alias is in the grant's allow-list, resolves the $NAME, and returns the
plaintext.

F3: the resolved value is held only in local Python memory. Never logged,
never put in os.environ, never written to a file.
"""

from __future__ import annotations

import os


class SecretsClient:
    """Async client for fetching secrets through the runtime grant endpoint."""

    async def get(self, alias: str) -> str:
        """Fetch the named secret from the Vault grant endpoint.

        Raises:
            RuntimeError: on 401 (grant expired), 403 (alias not in grant),
                          or any other non-200 response.
            RuntimeError: when AGD_VAULT_GRANT_URL / AGD_VAULT_GRANT_TOKEN
                          are not set in the subprocess env.
        """
        import httpx

        grant_url = os.environ.get("AGD_VAULT_GRANT_URL", "")
        grant_token = os.environ.get("AGD_VAULT_GRANT_TOKEN", "")

        if not grant_url or not grant_token:
            raise RuntimeError(
                "agd_runtime.secrets.get: AGD_VAULT_GRANT_URL / AGD_VAULT_GRANT_TOKEN "
                "not set — agent must be run via the n8n Agency runner with bindings enabled"
            )

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    grant_url,
                    params={"alias": alias},
                    headers={"Authorization": f"Bearer {grant_token}"},
                )
        except httpx.RequestError as exc:
            raise RuntimeError(f"agd_runtime.secrets.get: network error: {exc}") from exc

        if resp.status_code == 401:
            raise RuntimeError(
                f"agd_runtime.secrets.get: grant expired or invalid (401) for alias {alias!r}"
            )
        if resp.status_code == 403:
            raise RuntimeError(
                f"agd_runtime.secrets.get: alias {alias!r} not in grant allow-list (403)"
            )
        if resp.status_code != 200:
            raise RuntimeError(
                f"agd_runtime.secrets.get: unexpected response {resp.status_code} for alias {alias!r}"
            )

        data = resp.json()
        value = data.get("value", "")
        if not value:
            raise RuntimeError(
                f"agd_runtime.secrets.get: vault returned empty value for alias {alias!r}"
            )
        # F3: value lives here in local memory; never goes into env, log, or DB.
        return value
