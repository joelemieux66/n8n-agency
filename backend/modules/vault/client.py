"""Async HTTP client for the upstream Go agent-vault API.

agent-vault runs as a separate container (ghcr.io/mfrostbutter/agent-vault:1.0.0)
on a single port (default :14321) serving admin REST API + web UI.
A separate MITM proxy runs on :14322 — used only by agent subprocesses
via HTTP_PROXY; never called from here.

Auth model:
  First boot:  AGD calls POST /v1/auth/register with a fixed owner email
               and the operator-supplied password. The returned session token
               is Fernet-wrapped at data/.vault_admin_token; email+password
               are Fernet-wrapped at data/.vault_admin_creds so re-login is
               possible after a container restart.
  Subsequent:  Token is loaded; if expired (401), a fresh login is performed
               using the stored credentials.

Service shape (upstream broker.Service):
  {host, auth: {type, token|key|...}, description?, enabled?}
  Auth types: "bearer" | "basic" | "api-key" | "custom" | "passthrough"

Credential keys must be SCREAMING_SNAKE_CASE (enforced by upstream).
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from pathlib import Path
from typing import Optional

import httpx
from pydantic import BaseModel

from backend.config import DATA_DIR, decrypt_value, encrypt_value

logger = logging.getLogger(__name__)

VAULT_ADMIN_TOKEN_FILE: Path = DATA_DIR / ".vault_admin_token"
VAULT_ADMIN_CREDS_FILE: Path = DATA_DIR / ".vault_admin_creds"
# Root CA of the vault's MITM proxy; agent subprocesses trust it via env.
VAULT_CA_FILE: Path = DATA_DIR / "vault-ca.pem"
_TIMEOUT = 10.0
_DEFAULT_VAULT = "default"
_AGD_OWNER_EMAIL = "agd-vault-owner@ageniusdesk.com"
_AGD_DEVICE_LABEL = "ageniusdesk"


def scoped_proxy_url(base_url: str, token: str, vault: str = _DEFAULT_VAULT) -> str:
    """HTTPS_PROXY value for a subprocess: the session token rides as proxy
    basic-auth (user=token, password=vault), the form agent-vault's own
    `run` command emits."""
    from urllib.parse import quote, urlsplit, urlunsplit

    u = urlsplit(base_url)
    host = u.hostname or ""
    if u.port:
        host = f"{host}:{u.port}"
    netloc = f"{quote(token, safe='')}:{quote(vault, safe='')}@{host}"
    return urlunsplit((u.scheme or "http", netloc, u.path, u.query, u.fragment))


# ── Exceptions ────────────────────────────────────────────────────────────────


class VaultUnavailable(Exception):
    """Vault URL is not configured or the container is unreachable."""


class VaultAdminAuthError(Exception):
    """Auth failed. Call bootstrap() to register or re-login."""


# ── Response / input models ───────────────────────────────────────────────────


class ServiceAuth(BaseModel):
    type: str  # "bearer" | "basic" | "api-key" | "custom" | "passthrough"
    token: Optional[str] = None       # bearer: credential key name (SCREAMING_SNAKE_CASE)
    username: Optional[str] = None    # basic: credential key for username
    password: Optional[str] = None    # basic: credential key for password (optional)
    key: Optional[str] = None         # api-key: credential key name
    header: Optional[str] = None      # api-key: header name (default "Authorization")
    prefix: Optional[str] = None      # api-key: value prefix (e.g. "ApiKey ")
    headers: Optional[dict[str, str]] = None  # custom: header templates


class ServiceSpec(BaseModel):
    """Matches broker.Service in the upstream Go codebase."""
    host: str
    auth: ServiceAuth
    description: Optional[str] = None
    enabled: Optional[bool] = None


class CredentialMeta(BaseModel):
    """Credential key metadata — values are never returned by the admin API."""
    name: str  # SCREAMING_SNAKE_CASE key


class LogEntry(BaseModel):
    """One row from GET /v1/vaults/{name}/logs."""
    id: int
    ingress: str
    method: str
    host: str
    path: str
    matched_service: str
    credential_keys: list[str]
    status: int
    latency_ms: int
    error_code: str
    actor_type: str
    actor_id: str
    created_at: str


# ── Client ────────────────────────────────────────────────────────────────────


class VaultClient:
    """Thin async wrapper over the upstream agent-vault REST API."""

    def __init__(self, admin_url: str | None) -> None:
        self._admin_url = admin_url

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _base(self) -> str:
        if not self._admin_url:
            raise VaultUnavailable("vault_admin_url is not configured")
        return self._admin_url.rstrip("/")

    def _load_token(self) -> str:
        if not VAULT_ADMIN_TOKEN_FILE.exists():
            raise VaultAdminAuthError(
                "No vault session token found — bootstrap Vault first."
            )
        return decrypt_value(VAULT_ADMIN_TOKEN_FILE.read_text().strip())

    def _save_token(self, token: str) -> None:
        VAULT_ADMIN_TOKEN_FILE.write_text(encrypt_value(token))
        try:
            VAULT_ADMIN_TOKEN_FILE.chmod(0o600)
        except OSError:
            pass

    def _load_creds(self) -> dict[str, str]:
        if not VAULT_ADMIN_CREDS_FILE.exists():
            return {}
        try:
            return json.loads(decrypt_value(VAULT_ADMIN_CREDS_FILE.read_text().strip()))
        except Exception:
            return {}

    def _save_creds(self, email: str, password: str) -> None:
        payload = json.dumps({"email": email, "password": password})
        VAULT_ADMIN_CREDS_FILE.write_text(encrypt_value(payload))
        try:
            VAULT_ADMIN_CREDS_FILE.chmod(0o600)
        except OSError:
            pass

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        params: dict | None = None,
        authed: bool = True,
    ) -> dict | None:
        base = self._base()
        headers: dict[str, str] = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if authed:
            headers["Authorization"] = f"Bearer {self._load_token()}"

        url = f"{base}{path}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
                if method == "GET":
                    r = await c.get(url, headers=headers, params=params)
                elif method == "POST":
                    r = await c.post(url, json=body, headers=headers)
                elif method == "PUT":
                    r = await c.put(url, json=body, headers=headers)
                elif method == "PATCH":
                    r = await c.patch(url, json=body, headers=headers)
                elif method == "DELETE":
                    # httpx supports json= on arbitrary request verbs
                    r = await c.request("DELETE", url, json=body, headers=headers)
                else:
                    raise VaultUnavailable(f"Unsupported HTTP method: {method}")
        except httpx.RequestError as exc:
            raise VaultUnavailable(f"Vault unreachable: {exc}") from exc

        if r.status_code in (401, 403):
            raise VaultAdminAuthError(
                f"Vault rejected auth ({r.status_code}). Re-bootstrap to obtain a fresh token."
            )
        r.raise_for_status()
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    # ── Auth helpers ──────────────────────────────────────────────────────────

    async def _login(self, email: str, password: str) -> str:
        """POST /v1/auth/login — refresh token from stored credentials."""
        base = self._base()
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
                r = await c.post(
                    f"{base}/v1/auth/login",
                    json={"email": email, "password": password, "device_label": _AGD_DEVICE_LABEL},
                    headers={"Content-Type": "application/json"},
                )
                r.raise_for_status()
        except httpx.RequestError as exc:
            raise VaultUnavailable(f"Vault unreachable: {exc}") from exc
        data = r.json()
        token = data.get("token", "")
        if not token:
            raise VaultAdminAuthError("Login did not return a session token.")
        self._save_token(token)
        return token

    async def _ensure_authed(self) -> None:
        """Verify current token works; re-login from stored creds if it doesn't."""
        try:
            await self._request("GET", "/v1/auth/me")
        except VaultAdminAuthError:
            creds = self._load_creds()
            if not creds:
                raise
            await self._login(creds["email"], creds["password"])

    # ── Public API ────────────────────────────────────────────────────────────

    async def health(self) -> bool:
        """GET /health — True when Vault returns 200."""
        try:
            base = self._base()
        except VaultUnavailable:
            return False
        try:
            async with httpx.AsyncClient(timeout=3.0) as c:
                r = await c.get(f"{base}/health")
                return r.status_code == 200
        except httpx.RequestError:
            return False

    async def status(self) -> dict:
        """GET /v1/status — {initialized, needs_first_user}. No auth required."""
        base = self._base()
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
                r = await c.get(f"{base}/v1/status")
                r.raise_for_status()
                return r.json()
        except httpx.RequestError as exc:
            raise VaultUnavailable(f"Vault unreachable: {exc}") from exc

    async def bootstrap(self, password: str) -> str:
        """Register AGD's owner account on a fresh vault instance.

        Uses the fixed AGD-owned email with the operator-supplied password.
        On success, the session token is persisted at data/.vault_admin_token
        and credentials at data/.vault_admin_creds.

        If the vault is already initialized, falls back to login (idempotent —
        safe to call again after credential loss or container restart).

        Returns the raw session token.
        """
        email = _AGD_OWNER_EMAIL
        base = self._base()
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
                r = await c.post(
                    f"{base}/v1/auth/register",
                    json={"email": email, "password": password, "device_label": _AGD_DEVICE_LABEL},
                    headers={"Content-Type": "application/json"},
                )
        except httpx.RequestError as exc:
            raise VaultUnavailable(f"Vault unreachable: {exc}") from exc

        if r.status_code not in (200, 201):
            # Vault already initialized — try login with the same credentials.
            if r.status_code in (409, 403, 503):
                token = await self._login(email, password)
                self._save_creds(email, password)
                return token
            r.raise_for_status()

        data = r.json()
        token = data.get("token", "")
        if token:
            self._save_token(token)
        self._save_creds(email, password)
        return token

    async def mint_scope_token(
        self,
        agent_id: str,
        allowed_services: list[str],
        ttl_seconds: int,
    ) -> str:
        """POST /v1/sessions — mint a scoped proxy token for an agent subprocess.

        The token is used as HTTP_PROXY basic-auth:
          HTTP_PROXY=http://<token>@vault:14322

        allowed_services is accepted for API compat but not forwarded to upstream —
        service scoping is controlled by the vault's broker config, not the session.
        """
        await self._ensure_authed()
        data = await self._request("POST", "/v1/sessions", body={
            "vault": _DEFAULT_VAULT,
            "vault_role": "proxy",
            "ttl_seconds": ttl_seconds,
        })
        return (data or {}).get("token", "")

    async def fetch_ca_pem(self) -> bytes:
        """GET /v1/mitm/ca.pem — the MITM proxy's root CA. Public endpoint; a
        404 means the proxy is not listening, which makes brokered egress
        impossible."""
        url = f"{self._base()}/v1/mitm/ca.pem"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
                r = await c.get(url)
        except httpx.RequestError as exc:
            raise VaultUnavailable(f"Vault unreachable: {exc}") from exc
        if r.status_code == 404:
            raise VaultUnavailable(
                "vault_mitm_disabled: the Vault MITM proxy is not listening; "
                "subprocess agents need it to authenticate egress"
            )
        r.raise_for_status()
        if b"BEGIN CERTIFICATE" not in r.content:
            raise VaultUnavailable("Vault returned something other than a PEM certificate")
        return r.content

    async def ensure_ca_file(self) -> Path:
        """Write the proxy CA to VAULT_CA_FILE (only when changed) and return its path."""
        pem = await self.fetch_ca_pem()
        if not VAULT_CA_FILE.exists() or VAULT_CA_FILE.read_bytes() != pem:
            VAULT_CA_FILE.parent.mkdir(parents=True, exist_ok=True)
            VAULT_CA_FILE.write_bytes(pem)
        return VAULT_CA_FILE

    async def revoke_scope_token(self, token: str) -> None:
        """No-op — upstream scoped sessions expire via TTL, no revoke endpoint exists."""
        logger.debug("revoke_scope_token: scoped sessions expire via TTL; no-op")

    async def list_services(self, vault: str = _DEFAULT_VAULT) -> list[ServiceSpec]:
        """GET /v1/vaults/{name}/services — list service definitions."""
        data = await self._request("GET", f"/v1/vaults/{vault}/services")
        items = (data or {}).get("services", [])
        result: list[ServiceSpec] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            auth_raw = item.get("auth", {})
            try:
                result.append(ServiceSpec(
                    host=item.get("host", ""),
                    auth=ServiceAuth(**auth_raw),
                    description=item.get("description"),
                    enabled=item.get("enabled"),
                ))
            except Exception as exc:
                logger.warning("list_services: skipping malformed entry: %s", exc)
        return result

    async def upsert_service(self, spec: ServiceSpec, vault: str = _DEFAULT_VAULT) -> None:
        """POST /v1/vaults/{name}/services — create or update a service definition."""
        body = spec.model_dump(exclude_none=True)
        await self._request("POST", f"/v1/vaults/{vault}/services", body={"services": [body]})

    async def delete_service(self, host: str, vault: str = _DEFAULT_VAULT) -> None:
        """DELETE /v1/vaults/{name}/services/{host} — remove a service definition."""
        encoded = urllib.parse.quote(host, safe="")
        await self._request("DELETE", f"/v1/vaults/{vault}/services/{encoded}")

    async def list_credentials(self, vault: str = _DEFAULT_VAULT) -> list[CredentialMeta]:
        """GET /v1/credentials?vault=default — list credential keys (values never returned)."""
        data = await self._request("GET", "/v1/credentials", params={"vault": vault})
        keys = (data or {}).get("keys", [])
        return [CredentialMeta(name=k) for k in keys]

    async def upsert_credential(self, name: str, value: str, vault: str = _DEFAULT_VAULT) -> None:
        """POST /v1/credentials — create or replace a credential.

        Key is normalised to SCREAMING_SNAKE_CASE as required by upstream.
        """
        key = name.upper().replace("-", "_").replace(" ", "_")
        await self._request("POST", "/v1/credentials", body={
            "vault": vault,
            "credentials": {key: value},
        })

    async def delete_credential(self, name: str, vault: str = _DEFAULT_VAULT) -> None:
        """DELETE /v1/credentials — remove a credential from vault."""
        key = name.upper().replace("-", "_").replace(" ", "_")
        await self._request("DELETE", "/v1/credentials", body={
            "vault": vault,
            "keys": [key],
        })

    async def audit_tail(
        self,
        vault: str = _DEFAULT_VAULT,
        limit: int = 50,
        after: int | None = None,
    ) -> list[LogEntry]:
        """GET /v1/vaults/{name}/logs — tail the vault request log."""
        params: dict[str, int] = {"limit": min(limit, 200)}
        if after is not None:
            params["after"] = after
        data = await self._request("GET", f"/v1/vaults/{vault}/logs", params=params)
        items = (data or {}).get("logs", [])
        result: list[LogEntry] = []
        for item in items:
            try:
                result.append(LogEntry(
                    id=item.get("id", 0),
                    ingress=item.get("ingress", ""),
                    method=item.get("method", ""),
                    host=item.get("host", ""),
                    path=item.get("path", ""),
                    matched_service=item.get("matched_service", ""),
                    credential_keys=item.get("credential_keys") or [],
                    status=item.get("status", 0),
                    latency_ms=item.get("latency_ms", 0),
                    error_code=item.get("error_code", ""),
                    actor_type=item.get("actor_type", ""),
                    actor_id=item.get("actor_id", ""),
                    created_at=item.get("created_at", ""),
                ))
            except Exception as exc:
                logger.warning("audit_tail: skipping malformed entry: %s", exc)
        return result


# ── Module-level factory ──────────────────────────────────────────────────────


def get_vault_client() -> VaultClient:
    """Return a VaultClient configured from app settings."""
    from backend.config import settings
    return VaultClient(admin_url=settings.vault_admin_url)
