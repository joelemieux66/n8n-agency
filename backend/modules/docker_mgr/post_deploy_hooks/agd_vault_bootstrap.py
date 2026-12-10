"""agd:vault_bootstrap — post-deploy hook for the Agent Vault tile.

Sequence:

  a. Poll vault_client.health() until True or 30 s elapsed.
  b. Read VAULT_MASTER_PASSWORD from Local Store (data/secrets.json) — NOT
     from os.environ; the hook intentionally ignores shell-env overrides.
  c. Call vault_client.bootstrap(master_password) → session token.
  d. Token is persisted by VaultClient._save_token() (Fernet-wrapped,
     chmod 0o600) — client.py already does this inside bootstrap().
  e. Push service registry from data/vault-default-services.json.
  f. Push credential opt-in list from data/vault-credential-opt-in.json.
  g. Write vault_admin_url / vault_proxy_url to settings (config.json).
  h. Return HookResult.

All steps are idempotent: re-running after a partial failure is safe.
The hook does NOT auto-push all Local Store secrets — only the explicit
opt-in list in data/vault-credential-opt-in.json.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from backend import state_store
from backend.config import DATA_DIR, SECRETS_FILE, decrypt_value, load_config, load_secrets, save_config
from backend.modules.docker_mgr.post_deploy_hooks import HookResult
from backend.modules.vault.client import ServiceAuth, ServiceSpec, VaultClient, VaultUnavailable

logger = logging.getLogger(__name__)

# Files that configure what gets pushed on bootstrap.
VAULT_DEFAULT_SERVICES_FILE: Path = DATA_DIR / "vault-default-services.json"
VAULT_CREDENTIAL_OPT_IN_FILE: Path = DATA_DIR / "vault-credential-opt-in.json"

_HEALTH_POLL_INTERVAL = 2.0  # seconds between health checks
_HEALTH_TIMEOUT = 30.0       # seconds before giving up on health


# ── Internal helpers ──────────────────────────────────────────────────────────


def _read_master_password() -> str | None:
    """Read VAULT_MASTER_PASSWORD from the secrets store directly (data/secrets.json when unbound).

    Intentionally does NOT fall back to os.environ — operators sometimes set
    this in their shell, but the hook must only use the authoritative Local
    Store copy so disaster-recovery bootstrap works correctly.

    Returns None when the secret is missing or empty.
    """
    if state_store.is_bound():
        store: dict[str, Any] = load_secrets()
    else:
        if not SECRETS_FILE.exists():
            return None
        try:
            store = json.loads(SECRETS_FILE.read_text())
        except Exception:
            return None

    entry = store.get("VAULT_MASTER_PASSWORD")
    if entry is None:
        return None

    # Legacy string entry (encrypted or plaintext).
    if isinstance(entry, str):
        val = decrypt_value(entry)
        return val or None

    # Compound secret — not expected for a password, but handle gracefully.
    if isinstance(entry, dict) and "fields" in entry:
        fields = entry.get("fields", {})
        val = decrypt_value(fields.get("value", ""))
        return val or None

    return None


def _load_default_services() -> list[ServiceSpec]:
    """Load service registry from data/vault-default-services.json.

    Falls back to a minimal hard-coded list when the file is absent so the
    hook can still succeed on a fresh install before the operator places the
    file.
    """
    if VAULT_DEFAULT_SERVICES_FILE.exists():
        try:
            raw: list[dict] = json.loads(VAULT_DEFAULT_SERVICES_FILE.read_text())
            return [ServiceSpec(**entry) for entry in raw]
        except Exception as exc:
            logger.error("vault_bootstrap: failed to load %s: %s", VAULT_DEFAULT_SERVICES_FILE, exc)

    # Hard-coded fallback — four required entries for standard AI tooling.
    logger.warning("vault_bootstrap: %s not found; using built-in fallback", VAULT_DEFAULT_SERVICES_FILE)
    return [
        ServiceSpec(host="api.anthropic.com",
                    auth=ServiceAuth(
                        type="custom",
                        headers={"x-api-key": "{{ANTHROPIC_API_KEY}}", "anthropic-version": "2023-06-01"},
                    ),
                    description="Anthropic Claude API"),
        ServiceSpec(host="api.openai.com",
                    auth=ServiceAuth(type="bearer", token="OPENAI_API_KEY"),
                    description="OpenAI API"),
        ServiceSpec(host="openrouter.ai",
                    auth=ServiceAuth(type="bearer", token="OPENROUTER_API_KEY"),
                    description="OpenRouter"),
        ServiceSpec(host="*.ollama.ai",
                    auth=ServiceAuth(type="passthrough"),
                    description="Ollama local models"),
        ServiceSpec(host="*.qdrant.io",
                    auth=ServiceAuth(type="api-key", key="QDRANT_API_KEY"),
                    description="Qdrant Cloud"),
    ]


def _load_credential_opt_in() -> list[dict[str, str]]:
    """Load operator-managed credential opt-in list.

    Returns a list of ``{"name": str, "secret_ref": str}`` entries.
    Empty by default — operators add entries to opt specific secrets in.
    """
    if VAULT_CREDENTIAL_OPT_IN_FILE.exists():
        try:
            data = json.loads(VAULT_CREDENTIAL_OPT_IN_FILE.read_text())
            if isinstance(data, list):
                return data
        except Exception as exc:
            logger.error("vault_bootstrap: failed to load %s: %s", VAULT_CREDENTIAL_OPT_IN_FILE, exc)
    return []


def _container_host_ports(container_id: str) -> tuple[str | None, str | None]:
    """Attempt to resolve the host-side ports for the vault container.

    Returns (admin_url, proxy_url) as strings like ``http://localhost:14321``.
    Falls back to None when Docker is unreachable or the container is not
    found — callers must handle None gracefully.
    """
    try:
        import aiodocker  # noqa: PLC0415

        # We're in an async context but need a synchronous call here.
        # Use a new event loop to avoid re-entering a running one.
        async def _inspect() -> dict:
            docker = aiodocker.Docker()
            try:
                container = await docker.containers.get(container_id)
                info = await container.show()
                return info
            finally:
                await docker.close()

        loop = asyncio.new_event_loop()
        try:
            info = loop.run_until_complete(_inspect())
        finally:
            loop.close()

        ports = (info.get("HostConfig") or {}).get("PortBindings") or {}
        admin_bindings = ports.get("14321/tcp") or []
        proxy_bindings = ports.get("14322/tcp") or []

        def _url(bindings: list[dict], default: int) -> str | None:
            if not bindings:
                return f"http://localhost:{default}"
            host_port = bindings[0].get("HostPort") or str(default)
            return f"http://localhost:{host_port}"

        return _url(admin_bindings, 14321), _url(proxy_bindings, 14322)
    except Exception as exc:
        logger.warning("vault_bootstrap: could not inspect container ports: %s", exc)
        return "http://localhost:14321", "http://localhost:14322"


def _persist_vault_urls(admin_url: str, proxy_url: str) -> None:
    """Write vault_admin_url / vault_proxy_url into config.json.

    These values are read by backend.config.settings at startup via
    pydantic-settings' env_file mechanism.  Writing them to config.json
    ensures they survive container restarts and are visible to the running
    process via the mutable settings object.
    """
    from backend.config import settings  # noqa: PLC0415

    # Update the in-memory settings object so the running process picks up
    # the new URLs immediately without a restart.
    settings.vault_admin_url = admin_url
    settings.vault_proxy_url = proxy_url

    # Also persist to config.json under a "vault" key so they survive restarts.
    config = load_config()
    vault_cfg = config.get("vault") or {}
    vault_cfg["admin_url"] = admin_url
    vault_cfg["proxy_url"] = proxy_url
    config["vault"] = vault_cfg
    save_config(config)
    logger.info("vault_bootstrap: persisted vault_admin_url=%s vault_proxy_url=%s", admin_url, proxy_url)


# ── Hook entry point ──────────────────────────────────────────────────────────


async def run(container_id: str) -> HookResult:
    """agd:vault_bootstrap hook — wire up a freshly deployed Agent Vault container."""
    from backend.config import settings  # noqa: PLC0415

    # ── a. Resolve admin URL ──────────────────────────────────────────────────
    # Use whatever is in settings (may be pre-configured in .env) or fall back
    # to the default localhost URL until step g writes the real one.
    admin_url = settings.vault_admin_url or "http://localhost:14321"
    vault = VaultClient(admin_url=admin_url)
    # Monkey-patch save_admin_jwt so JWT persists even before settings is updated.
    # The VaultClient._save_admin_jwt already Fernet-wraps and chmods 0o600.

    # ── a. Health poll ────────────────────────────────────────────────────────
    logger.info("vault_bootstrap: polling vault health at %s", admin_url)
    deadline = asyncio.get_event_loop().time() + _HEALTH_TIMEOUT
    healthy = False
    while asyncio.get_event_loop().time() < deadline:
        healthy = await vault.health()
        if healthy:
            break
        await asyncio.sleep(_HEALTH_POLL_INTERVAL)

    if not healthy:
        logger.error("vault_bootstrap: vault did not become healthy within %ds", int(_HEALTH_TIMEOUT))
        return HookResult(hook="agd:vault_bootstrap", ok=False, reason="vault_unreachable")

    logger.info("vault_bootstrap: vault is healthy")

    # ── b. Read master password from Local Store ──────────────────────────────
    master_password = _read_master_password()
    if not master_password:
        logger.error("vault_bootstrap: VAULT_MASTER_PASSWORD not found in data/secrets.json")
        return HookResult(hook="agd:vault_bootstrap", ok=False, reason="master_password_missing")

    # ── c. Bootstrap → session token ─────────────────────────────────────────
    # vault.bootstrap() calls POST /v1/auth/register and returns a session token.
    try:
        token = await vault.bootstrap(master_password)
    except Exception as exc:
        logger.error("vault_bootstrap: bootstrap call failed: %s", exc)
        return HookResult(hook="agd:vault_bootstrap", ok=False, reason="bootstrap_rejected",
                          details={"error": str(exc)})

    if not token:
        logger.error("vault_bootstrap: bootstrap returned empty token")
        return HookResult(hook="agd:vault_bootstrap", ok=False, reason="bootstrap_rejected",
                          details={"error": "empty token in response"})

    # ── d. Token persisted ────────────────────────────────────────────────────
    # vault.bootstrap() already called _save_token() which writes
    # data/.vault_admin_token Fernet-wrapped at 0o600.
    logger.info("vault_bootstrap: session token persisted at data/.vault_admin_token")

    # ── e. Push service registry ──────────────────────────────────────────────
    services = _load_default_services()
    services_pushed = 0
    for spec in services:
        try:
            await vault.upsert_service(spec)
            services_pushed += 1
            logger.debug("vault_bootstrap: upserted service %r", spec.host)
        except VaultUnavailable as exc:
            logger.error("vault_bootstrap: could not upsert service %r: %s", spec.host, exc)
        except Exception as exc:  # noqa: BLE001
            logger.error("vault_bootstrap: unexpected error upserting service %r: %s", spec.host, exc)

    logger.info("vault_bootstrap: pushed %d/%d services", services_pushed, len(services))

    # ── f. Push operator opt-in credentials ──────────────────────────────────
    opt_in = _load_credential_opt_in()
    credentials_pushed = 0
    for entry in opt_in:
        cred_name = entry.get("name", "")
        secret_ref = entry.get("secret_ref", "")
        if not cred_name or not secret_ref:
            logger.warning("vault_bootstrap: skipping malformed opt-in entry: %r", entry)
            continue
        # Resolve the secret value from the Local Store.
        from backend.config import decrypt_value as _dv  # noqa: PLC0415
        value = _dv(f"${secret_ref}" if not secret_ref.startswith("$") else secret_ref)
        if not value or value == secret_ref:
            logger.warning("vault_bootstrap: secret %r not found in Local Store; skipping", secret_ref)
            continue
        try:
            await vault.upsert_credential(cred_name, value)
            credentials_pushed += 1
            logger.debug("vault_bootstrap: upserted credential %r", cred_name)
        except Exception as exc:  # noqa: BLE001
            logger.error("vault_bootstrap: could not upsert credential %r: %s", cred_name, exc)

    logger.info("vault_bootstrap: pushed %d/%d opt-in credentials", credentials_pushed, len(opt_in))

    # ── g. Persist vault URLs ─────────────────────────────────────────────────
    resolved_admin_url, resolved_proxy_url = _container_host_ports(container_id)
    if resolved_admin_url and resolved_proxy_url:
        _persist_vault_urls(resolved_admin_url, resolved_proxy_url)

    # ── h. Return success ─────────────────────────────────────────────────────
    return HookResult(
        hook="agd:vault_bootstrap",
        ok=True,
        details={
            "services_pushed": services_pushed,
            "credentials_pushed": credentials_pushed,
            "vault_admin_url": resolved_admin_url or admin_url,
            "vault_proxy_url": resolved_proxy_url or settings.vault_proxy_url,
        },
    )
