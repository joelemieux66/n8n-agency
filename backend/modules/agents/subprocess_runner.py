"""Subprocess runner — spawns an agent module as a bounded subprocess.

Security model: the child gets HTTPS_PROXY pointing at the Vault MITM proxy
with a per-run scope token, plus CA trust for the proxy's root certificate.
The proxy injects provider credentials at egress. The child never holds a
key: provider SDK env vars carry a placeholder so the SDKs construct.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


async def run(
    agent_module: str,
    contract: Any,
    *,
    extra_env: dict[str, str] | None = None,
) -> dict:
    """Spawn *agent_module* (absolute path to a .py file) as a subprocess.

    Mints a Vault scope token pre-spawn, refreshes the proxy CA, builds a
    clean env (no os.environ.copy(), no credentials), waits for completion,
    and returns the parsed contents of ``output.json`` from the artifact dir.

    Raises:
        VaultUnavailable: if vault_proxy_url is not configured.
        ValueError: if a secret alias has no Vault service mapping.
        TimeoutError: if the agent exceeds max_wall_clock_seconds.
        RuntimeError: on non-zero exit or missing output.json.
    """
    from backend.config import settings
    from backend.modules.agents.builder import _build_subprocess_env, _vault_ca_path
    from backend.modules.vault.client import VaultUnavailable, get_vault_client
    from backend.modules.vault.service_map import UnknownSecretError, service_for_secret

    if not settings.vault_proxy_url:
        raise VaultUnavailable(
            "vault_proxy_unconfigured: bootstrap Agent Vault before running subprocess agents"
        )

    vault_client = get_vault_client()
    scope_token = ""
    try:
        services = [service_for_secret(s) for s in (contract.allowed_secrets or [])]
        scope_token = await vault_client.mint_scope_token(
            agent_id=contract.run_id,
            allowed_services=services,
            ttl_seconds=int(contract.max_wall_clock_seconds + 60),
        )
    except UnknownSecretError as exc:
        raise ValueError(f"unknown_secret_alias: {exc.name}") from exc

    ca_path = await _vault_ca_path(vault_client)
    env = _build_subprocess_env(contract, contract.run_id, scope_token, ca_path=ca_path)
    if extra_env:
        env.update(extra_env)

    artifact_dir: Path = contract.resolved_artifact_dir()
    output_path = artifact_dir / "output.json"

    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            agent_module,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(),
                timeout=float(contract.max_wall_clock_seconds),
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise TimeoutError(
                f"Agent subprocess exceeded wall-clock limit ({contract.max_wall_clock_seconds}s)"
            )

        if proc.returncode != 0:
            err_text = (stderr or b"").decode(errors="replace").strip()
            raise RuntimeError(
                f"Agent subprocess exited {proc.returncode}: {err_text[-500:]}"
            )

        if output_path.exists():
            return json.loads(output_path.read_text(encoding="utf-8"))

        # Fallback: try parsing stdout as JSON
        stdout_text = (stdout or b"").decode(errors="replace").strip()
        if stdout_text:
            try:
                return json.loads(stdout_text)
            except json.JSONDecodeError:
                pass

        raise RuntimeError("Agent subprocess produced no output.json and no JSON stdout")

    finally:
        if scope_token:
            try:
                await vault_client.revoke_scope_token(scope_token)
            except Exception:
                pass
