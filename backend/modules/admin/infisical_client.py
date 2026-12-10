"""Thin async client for the Infisical REST API (v3).

Auth: universal-auth machine identity (clientId + secret -> short-lived access
token, cached). The CLI/token is never stored statically. A legacy static
INFISICAL_TOKEN is still honored if present (takes precedence) for back-compat.

Config via env vars (read per-call so operator rotations take effect without a
container restart; the access token is cached until shortly before expiry):
  INFISICAL_HOST                          - base URL, required
  INFISICAL_MACHINE_IDENTITY_CLIENT_ID    - universal-auth client id
  INFISICAL_MACHINE_IDENTITY_CLIENT_SECRET- universal-auth client secret
  INFISICAL_TOKEN                         - (optional, legacy) static bearer token; wins if set
  INFISICAL_PROJECT_ID                    - workspace/project ID (Infisical project settings)
  INFISICAL_ENV                           - default environment slug, default prod
  INFISICAL_PATH                          - default secret path, default /
"""

import logging
import os
import secrets
import time

import httpx

logger = logging.getLogger(__name__)

# Cached universal-auth access token: {"value": <jwt>, "expires": <epoch-seconds>}.
_tok_cache: dict = {"value": None, "expires": 0.0}


def _host() -> str:
    return os.environ.get("INFISICAL_HOST", "").rstrip("/")


def _client_id() -> str:
    return os.environ.get("INFISICAL_MACHINE_IDENTITY_CLIENT_ID", "")


def _client_secret() -> str:
    return os.environ.get("INFISICAL_MACHINE_IDENTITY_CLIENT_SECRET", "")


def _project_id() -> str:
    return os.environ.get("INFISICAL_PROJECT_ID", "")


def _default_env() -> str:
    return os.environ.get("INFISICAL_ENV", "prod")


def _default_path() -> str:
    return os.environ.get("INFISICAL_PATH", "/")


def is_configured() -> bool:
    """Sync presence check (no network). Auth = a static token OR a universal-auth
    machine identity, plus a project id and a host."""
    has_auth = bool(os.environ.get("INFISICAL_TOKEN")) or bool(_client_id() and _client_secret())
    return has_auth and bool(_project_id()) and bool(_host())


async def _get_token() -> str:
    """Return a bearer token. Prefers an explicit INFISICAL_TOKEN (legacy); else
    performs a universal-auth login with the machine identity and caches the
    access token until ~60s before expiry. Returns '' if nothing is configured."""
    static = os.environ.get("INFISICAL_TOKEN", "")
    if static:
        return static
    cid, csec = _client_id(), _client_secret()
    if not (cid and csec):
        return ""
    now = time.time()
    if _tok_cache["value"] and _tok_cache["expires"] > now + 60:
        return _tok_cache["value"]
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(
            f"{_host()}/api/v1/auth/universal-auth/login",
            json={"clientId": cid, "clientSecret": csec},
        )
        r.raise_for_status()
        data = r.json()
    _tok_cache["value"] = data["accessToken"]
    ttl = float(data.get("expiresIn") or data.get("accessTokenTTL") or 2592000)
    _tok_cache["expires"] = now + ttl
    logger.info("Infisical: minted universal-auth access token (ttl=%ss)", int(ttl))
    return _tok_cache["value"]


async def _auth_headers() -> dict:
    return {"Authorization": f"Bearer {await _get_token()}", "Content-Type": "application/json"}


def _env(env: str) -> str:
    return env or _default_env()


def _path(path: str) -> str:
    return path or _default_path()


async def list_folders(env: str = "", path: str = "") -> list[dict]:
    params = {
        "workspaceId": _project_id(),
        "environment": _env(env),
        "path": _path(path),
    }
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(f"{_host()}/api/v1/folders", headers=await _auth_headers(), params=params)
        r.raise_for_status()
        return r.json().get("folders", [])


async def list_secrets(env: str = "", path: str = "") -> list[dict]:
    params = {
        "workspaceId": _project_id(),
        "environment": _env(env),
        "secretPath": _path(path),
        "expandSecretReferences": "false",
        "recursive": "false",
        "include_imports": "false",
    }
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(f"{_host()}/api/v3/secrets/raw", headers=await _auth_headers(), params=params)
        r.raise_for_status()
        return r.json().get("secrets", [])


async def create_secret(name: str, value: str, comment: str = "", env: str = "", path: str = "") -> dict:
    body = {
        "workspaceId": _project_id(),
        "environment": _env(env),
        "secretPath": _path(path),
        "secretValue": value,
        "secretComment": comment,
    }
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.post(f"{_host()}/api/v3/secrets/raw/{name}", headers=await _auth_headers(), json=body)
        r.raise_for_status()
        return r.json().get("secret", {})


async def update_secret(name: str, value: str, env: str = "", path: str = "") -> dict:
    body = {
        "workspaceId": _project_id(),
        "environment": _env(env),
        "secretPath": _path(path),
        "secretValue": value,
    }
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.patch(f"{_host()}/api/v3/secrets/raw/{name}", headers=await _auth_headers(), json=body)
        r.raise_for_status()
        return r.json().get("secret", {})


async def delete_secret(name: str, env: str = "", path: str = "") -> None:
    body = {
        "workspaceId": _project_id(),
        "environment": _env(env),
        "secretPath": _path(path),
    }
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.delete(f"{_host()}/api/v3/secrets/raw/{name}", headers=await _auth_headers(), json=body)
        r.raise_for_status()


def generate_token(prefix: str = "") -> str:
    """Generate a 32-byte hex token for secret rotation."""
    return f"{prefix}{secrets.token_hex(32)}"


async def hydrate_env(env: str = "", path: str = "", overwrite: bool = False) -> int:
    """Populate os.environ from Infisical at boot.

    Precedence by design: container env > vault > defaults. With the default
    `overwrite=False`, any name already set in os.environ (via .env or the
    compose `environment:` block) wins over the vault value. Flip to True only
    when the vault is the authoritative source.
    `_resolve_secret_ref` checks env before secrets.json, so any `$VAR` reference
    whose value lives only in Infisical resolves without touching the local store.
    Names that are process configuration (`config.env_ref_allowed`) are the exception:
    they are loaded here for the app to read but never resolve as a `$VAR` reference.
    Skips silently when Infisical is not configured or unreachable.
    """
    if not is_configured():
        logger.info("Infisical not configured, skipping env hydrate")
        return 0
    try:
        items = await list_secrets(env=env, path=path)
    except Exception as e:
        logger.warning("Infisical hydrate skipped: %s", e)
        return 0
    loaded = 0
    skipped = 0
    for item in items:
        name = item.get("secretKey") or ""
        value = item.get("secretValue")
        if not name or value is None:
            continue
        if not overwrite and name in os.environ:
            logger.info("Infisical hydrate: %s already set in env, keeping operator value", name)
            skipped += 1
            continue
        os.environ[name] = value
        logger.info("Infisical hydrate: loaded %s from vault", name)
        loaded += 1
    logger.info("Infisical hydrate: %d loaded, %d kept from env", loaded, skipped)
    return loaded
