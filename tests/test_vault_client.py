"""Tests for backend.modules.vault.client — mocked Vault admin API calls.

Rewritten 2026-06-10 against the current client surface (Fable review finding F3).
The previous version targeted a removed API shape (`AuditEntry`, `/admin/*`
endpoints, `ServiceSpec(name, host_pattern, ...)`); the import error blocked the
whole suite at collection. The current client speaks the upstream agent-vault
`/v1/*` API. `audit_tail` is a rename of the old audit surface (returns `LogEntry`),
not a removal — it is still covered here.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from backend.modules.vault.client import (
    CredentialMeta,
    LogEntry,
    ServiceAuth,
    ServiceSpec,
    VaultAdminAuthError,
    VaultClient,
    VaultUnavailable,
)

_BASE = "http://vault:14321"
_TOKEN = "test-session-token"


def _client(url: str | None = _BASE) -> VaultClient:
    """Return a VaultClient with all token/credential file IO stubbed out."""
    c = VaultClient(admin_url=url)
    c._load_token = lambda: _TOKEN          # bypass decrypt + file read
    c._save_token = lambda token: None      # bypass encrypt + file write
    c._load_creds = lambda: {"email": "agd-vault-owner@ageniusdesk.com", "password": "pw"}
    c._save_creds = lambda email, password: None
    return c


# ── VaultUnavailable when URL is unset ────────────────────────────────────────


@pytest.mark.asyncio
async def test_health_returns_false_when_url_unset() -> None:
    c = VaultClient(admin_url=None)
    # health() catches VaultUnavailable internally and returns False
    assert await c.health() is False


@pytest.mark.asyncio
async def test_request_raises_unavailable_when_url_unset() -> None:
    c = VaultClient(admin_url=None)
    with pytest.raises(VaultUnavailable):
        await c.list_services()


# ── health() ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@respx.mock
async def test_health_true_on_200() -> None:
    respx.get(f"{_BASE}/health").mock(return_value=httpx.Response(200))
    assert await _client().health() is True


@pytest.mark.asyncio
@respx.mock
async def test_health_false_on_503() -> None:
    respx.get(f"{_BASE}/health").mock(return_value=httpx.Response(503))
    assert await _client().health() is False


@pytest.mark.asyncio
@respx.mock
async def test_health_false_on_network_error() -> None:
    respx.get(f"{_BASE}/health").mock(side_effect=httpx.ConnectError("refused"))
    assert await _client().health() is False


# ── status() ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@respx.mock
async def test_status_returns_json() -> None:
    respx.get(f"{_BASE}/v1/status").mock(
        return_value=httpx.Response(200, json={"initialized": True, "needs_first_user": False})
    )
    result = await _client().status()
    assert result == {"initialized": True, "needs_first_user": False}


@pytest.mark.asyncio
@respx.mock
async def test_status_network_error_raises_unavailable() -> None:
    respx.get(f"{_BASE}/v1/status").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(VaultUnavailable, match="unreachable"):
        await _client().status()


# ── bootstrap() ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@respx.mock
async def test_bootstrap_registers_and_saves() -> None:
    respx.post(f"{_BASE}/v1/auth/register").mock(
        return_value=httpx.Response(200, json={"token": "fresh-token"})
    )
    c = VaultClient(admin_url=_BASE)
    saved_tokens: list[str] = []
    saved_creds: list[tuple[str, str]] = []
    c._save_token = lambda token: saved_tokens.append(token)
    c._save_creds = lambda email, password: saved_creds.append((email, password))

    result = await c.bootstrap("s3cr3t-master")

    assert result == "fresh-token"
    assert saved_tokens == ["fresh-token"]
    assert saved_creds and saved_creds[0][1] == "s3cr3t-master"


@pytest.mark.asyncio
@respx.mock
async def test_bootstrap_already_initialized_falls_back_to_login() -> None:
    # Vault already has the owner registered → 409 → client logs in instead.
    respx.post(f"{_BASE}/v1/auth/register").mock(return_value=httpx.Response(409))
    login = respx.post(f"{_BASE}/v1/auth/login").mock(
        return_value=httpx.Response(200, json={"token": "login-token"})
    )
    c = VaultClient(admin_url=_BASE)
    c._save_token = lambda token: None
    c._save_creds = lambda email, password: None

    result = await c.bootstrap("pw")

    assert result == "login-token"
    assert login.called


@pytest.mark.asyncio
@respx.mock
async def test_bootstrap_sends_no_auth_header() -> None:
    route = respx.post(f"{_BASE}/v1/auth/register").mock(
        return_value=httpx.Response(200, json={"token": "t"})
    )
    c = VaultClient(admin_url=_BASE)
    c._save_token = lambda _: None
    c._save_creds = lambda *_: None
    await c.bootstrap("pw")

    assert "Authorization" not in route.calls.last.request.headers


# ── 401/403 → VaultAdminAuthError ─────────────────────────────────────────────


@pytest.mark.asyncio
@respx.mock
async def test_401_raises_vault_admin_auth_error() -> None:
    respx.get(f"{_BASE}/v1/vaults/default/services").mock(return_value=httpx.Response(401))
    with pytest.raises(VaultAdminAuthError):
        await _client().list_services()


@pytest.mark.asyncio
@respx.mock
async def test_403_on_credentials_raises_auth_error() -> None:
    respx.get(f"{_BASE}/v1/credentials").mock(return_value=httpx.Response(403))
    with pytest.raises(VaultAdminAuthError):
        await _client().list_credentials()


# ── Network error / timeout → VaultUnavailable ───────────────────────────────


@pytest.mark.asyncio
@respx.mock
async def test_network_error_raises_vault_unavailable() -> None:
    respx.get(f"{_BASE}/v1/vaults/default/services").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(VaultUnavailable, match="unreachable"):
        await _client().list_services()


@pytest.mark.asyncio
@respx.mock
async def test_timeout_raises_vault_unavailable() -> None:
    # mint_scope_token first calls _ensure_authed (GET /v1/auth/me), then POST /v1/sessions.
    respx.get(f"{_BASE}/v1/auth/me").mock(return_value=httpx.Response(200, json={}))
    respx.post(f"{_BASE}/v1/sessions").mock(side_effect=httpx.TimeoutException("timed out"))
    with pytest.raises(VaultUnavailable, match="unreachable"):
        await _client().mint_scope_token("run-1", ["anthropic"], 300)


# ── mint_scope_token() ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@respx.mock
async def test_mint_scope_token_happy_path() -> None:
    respx.get(f"{_BASE}/v1/auth/me").mock(return_value=httpx.Response(200, json={}))
    respx.post(f"{_BASE}/v1/sessions").mock(
        return_value=httpx.Response(200, json={"token": "scope-jwt"})
    )
    result = await _client().mint_scope_token(
        agent_id="run-abc", allowed_services=["anthropic", "openai"], ttl_seconds=600
    )
    assert result == "scope-jwt"


@pytest.mark.asyncio
@respx.mock
async def test_mint_scope_token_sends_session_body() -> None:
    respx.get(f"{_BASE}/v1/auth/me").mock(return_value=httpx.Response(200, json={}))
    route = respx.post(f"{_BASE}/v1/sessions").mock(
        return_value=httpx.Response(200, json={"token": "t"})
    )
    await _client().mint_scope_token("run-1", ["openai"], 300)

    body = json.loads(route.calls.last.request.content)
    # Service scoping is controlled by the broker config, not the session body:
    # allowed_services is accepted for API compat but NOT forwarded.
    assert body["vault"] == "default"
    assert body["vault_role"] == "proxy"
    assert body["ttl_seconds"] == 300
    assert "allowed_services" not in body


# ── re-login on expired token (_ensure_authed) ────────────────────────────────


@pytest.mark.asyncio
@respx.mock
async def test_ensure_authed_relogins_on_expired_token() -> None:
    # First /v1/auth/me 401s (token expired) → client re-logs-in from stored creds,
    # then the session mint succeeds.
    respx.get(f"{_BASE}/v1/auth/me").mock(return_value=httpx.Response(401))
    login = respx.post(f"{_BASE}/v1/auth/login").mock(
        return_value=httpx.Response(200, json={"token": "re-login-token"})
    )
    respx.post(f"{_BASE}/v1/sessions").mock(
        return_value=httpx.Response(200, json={"token": "scope"})
    )
    result = await _client().mint_scope_token("run-1", ["openai"], 120)
    assert result == "scope"
    assert login.called


# ── list_services() / upsert_service() / delete_service() ────────────────────


@pytest.mark.asyncio
@respx.mock
async def test_list_services_happy_path() -> None:
    respx.get(f"{_BASE}/v1/vaults/default/services").mock(return_value=httpx.Response(200, json={
        "services": [
            {"host": "api.anthropic.com", "auth": {"type": "bearer", "token": "ANTHROPIC_KEY"}},
            {"host": "api.openai.com", "auth": {"type": "bearer", "token": "OPENAI_KEY"},
             "description": "OpenAI", "enabled": True},
        ]
    }))
    result = await _client().list_services()
    assert len(result) == 2
    assert all(isinstance(s, ServiceSpec) for s in result)
    assert result[0].host == "api.anthropic.com"
    assert result[0].auth.type == "bearer"
    assert result[1].enabled is True


@pytest.mark.asyncio
@respx.mock
async def test_list_services_skips_malformed_entry() -> None:
    respx.get(f"{_BASE}/v1/vaults/default/services").mock(return_value=httpx.Response(200, json={
        "services": [
            "not-a-dict",
            {"host": "api.openai.com", "auth": {"type": "bearer", "token": "OPENAI_KEY"}},
        ]
    }))
    result = await _client().list_services()
    assert len(result) == 1
    assert result[0].host == "api.openai.com"


@pytest.mark.asyncio
@respx.mock
async def test_upsert_service_sends_spec_wrapped() -> None:
    route = respx.post(f"{_BASE}/v1/vaults/default/services").mock(
        return_value=httpx.Response(200, json={})
    )
    spec = ServiceSpec(host="api.qdrant.io", auth=ServiceAuth(type="api-key", key="QDRANT_KEY"))
    await _client().upsert_service(spec)

    body = json.loads(route.calls.last.request.content)
    assert isinstance(body["services"], list)
    assert body["services"][0]["host"] == "api.qdrant.io"
    assert body["services"][0]["auth"]["type"] == "api-key"


@pytest.mark.asyncio
@respx.mock
async def test_delete_service_encodes_host() -> None:
    route = respx.delete(f"{_BASE}/v1/vaults/default/services/api.anthropic.com").mock(
        return_value=httpx.Response(204)
    )
    await _client().delete_service("api.anthropic.com")
    assert route.called


# ── list_credentials() / upsert_credential() / delete_credential() ────────────


@pytest.mark.asyncio
@respx.mock
async def test_list_credentials_happy_path() -> None:
    route = respx.get(f"{_BASE}/v1/credentials").mock(return_value=httpx.Response(200, json={
        "keys": ["ANTHROPIC_KEY", "OPENAI_KEY"]
    }))
    result = await _client().list_credentials()
    assert len(result) == 2
    assert all(isinstance(c, CredentialMeta) for c in result)
    assert {c.name for c in result} == {"ANTHROPIC_KEY", "OPENAI_KEY"}
    # vault is passed as a query param, not in the path
    assert route.calls.last.request.url.params["vault"] == "default"


@pytest.mark.asyncio
@respx.mock
async def test_upsert_credential_normalises_key_and_sends_value() -> None:
    route = respx.post(f"{_BASE}/v1/credentials").mock(return_value=httpx.Response(200, json={}))
    await _client().upsert_credential("openai-key", "sk-real-key")

    body = json.loads(route.calls.last.request.content)
    assert body["vault"] == "default"
    # key is normalised to SCREAMING_SNAKE_CASE
    assert body["credentials"] == {"OPENAI_KEY": "sk-real-key"}


@pytest.mark.asyncio
@respx.mock
async def test_delete_credential_sends_normalised_key() -> None:
    route = respx.delete(f"{_BASE}/v1/credentials").mock(return_value=httpx.Response(204))
    await _client().delete_credential("openai key")

    body = json.loads(route.calls.last.request.content)
    assert body["vault"] == "default"
    assert body["keys"] == ["OPENAI_KEY"]


# ── audit_tail() ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@respx.mock
async def test_audit_tail_happy_path() -> None:
    respx.get(f"{_BASE}/v1/vaults/default/logs").mock(return_value=httpx.Response(200, json={
        "logs": [
            {
                "id": 1, "ingress": "proxy", "method": "POST", "host": "api.anthropic.com",
                "path": "/v1/messages", "matched_service": "anthropic",
                "credential_keys": ["ANTHROPIC_KEY"], "status": 200, "latency_ms": 42,
                "error_code": "", "actor_type": "agent", "actor_id": "run-abc",
                "created_at": "2026-06-10T12:00:00Z",
            }
        ]
    }))
    result = await _client().audit_tail(limit=50)
    assert len(result) == 1
    assert isinstance(result[0], LogEntry)
    assert result[0].matched_service == "anthropic"
    assert result[0].credential_keys == ["ANTHROPIC_KEY"]


@pytest.mark.asyncio
@respx.mock
async def test_audit_tail_caps_limit_and_passes_after() -> None:
    route = respx.get(f"{_BASE}/v1/vaults/default/logs").mock(
        return_value=httpx.Response(200, json={"logs": []})
    )
    await _client().audit_tail(limit=9999, after=100)

    params = route.calls.last.request.url.params
    assert params["limit"] == "200"   # capped at 200
    assert params["after"] == "100"


# ── No-value-leak property across all response models ────────────────────────


def test_credential_meta_has_no_value_field() -> None:
    assert "value" not in CredentialMeta.model_fields


def test_service_spec_has_no_value_field() -> None:
    assert "value" not in ServiceSpec.model_fields


def test_log_entry_has_no_value_field() -> None:
    assert "value" not in LogEntry.model_fields


# ── MITM proxy: scoped HTTPS_PROXY URL and root CA ───────────────────────────


def test_scoped_proxy_url_carries_token_and_vault_as_proxy_auth() -> None:
    from backend.modules.vault.client import scoped_proxy_url

    assert scoped_proxy_url("http://vault:14322", "tok-1") == "http://tok-1:default@vault:14322"
    assert scoped_proxy_url("http://vault:14322/", "a b/c", "v2") == "http://a%20b%2Fc:v2@vault:14322/"


@pytest.mark.asyncio
@respx.mock
async def test_fetch_ca_pem_returns_the_certificate() -> None:
    pem = b"-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
    respx.get(f"{_BASE}/v1/mitm/ca.pem").mock(
        return_value=httpx.Response(200, content=pem, headers={"X-MITM-Port": "14322"})
    )
    assert await _client().fetch_ca_pem() == pem


@pytest.mark.asyncio
@respx.mock
async def test_fetch_ca_pem_404_means_mitm_disabled() -> None:
    respx.get(f"{_BASE}/v1/mitm/ca.pem").mock(return_value=httpx.Response(404, text="MITM proxy is not enabled"))
    with pytest.raises(VaultUnavailable, match="vault_mitm_disabled"):
        await _client().fetch_ca_pem()


@pytest.mark.asyncio
@respx.mock
async def test_fetch_ca_pem_rejects_non_pem_bodies() -> None:
    respx.get(f"{_BASE}/v1/mitm/ca.pem").mock(return_value=httpx.Response(200, text="<html>login</html>"))
    with pytest.raises(VaultUnavailable):
        await _client().fetch_ca_pem()


@pytest.mark.asyncio
@respx.mock
async def test_ensure_ca_file_writes_once_and_refreshes_on_change(tmp_path, monkeypatch) -> None:
    from backend.modules.vault import client as vault_client

    target = tmp_path / "vault-ca.pem"
    monkeypatch.setattr(vault_client, "VAULT_CA_FILE", target)
    pem_v1 = b"-----BEGIN CERTIFICATE-----\nv1\n-----END CERTIFICATE-----\n"
    pem_v2 = b"-----BEGIN CERTIFICATE-----\nv2\n-----END CERTIFICATE-----\n"
    route = respx.get(f"{_BASE}/v1/mitm/ca.pem").mock(return_value=httpx.Response(200, content=pem_v1))

    assert await _client().ensure_ca_file() == target
    assert target.read_bytes() == pem_v1
    first_mtime = target.stat().st_mtime_ns

    assert await _client().ensure_ca_file() == target
    assert target.stat().st_mtime_ns == first_mtime, "unchanged CA must not be rewritten"

    route.mock(return_value=httpx.Response(200, content=pem_v2))
    await _client().ensure_ca_file()
    assert target.read_bytes() == pem_v2
