"""S2.5.4 — subprocess env security boundary tests.

The boundary, made executable:

1. The env from `_build_subprocess_env` is built from scratch. It never
   inherits `os.environ`, so a key the operator exported in their shell
   cannot leak into an agent.
2. Egress goes through the Vault MITM proxy: HTTPS_PROXY carries the run's
   scope token as proxy auth and the CA-trust variables point at the
   proxy's root certificate. The proxy injects provider credentials at the
   network layer.
3. Provider SDK env vars hold a placeholder so the SDKs construct. No real
   credential value ever reaches the child, and the runner never resolves
   one (spec 2026-09-05-lint-and-defect-remediation.md 2.5, option 1).
"""
from __future__ import annotations

import asyncio
import re
import unittest.mock as mock
from pathlib import Path

import pytest

from backend.modules.agents import subprocess_runner
from backend.modules.agents.builder import SDK_KEY_PLACEHOLDER, _build_subprocess_env
from backend.modules.execution_contracts.contracts import ExecutionContract

# ── Helpers ──────────────────────────────────────────────────────────────────

_FORBIDDEN = re.compile(
    r"(_KEY|_TOKEN|_SECRET|OPENAI|ANTHROPIC|VOYAGE|INFISICAL)",
    re.IGNORECASE,
)
_ALLOWED = {
    "AGD_SCOPE_TOKEN",
    "AGD_AGENT_ID",
    "AGD_ARTIFACT_DIR",
    "HTTPS_PROXY",
    "NO_PROXY",
    "NODE_USE_ENV_PROXY",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
    "PATH",
    "PYTHONPATH",
}
_CA_VARS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")
_VAULT = "http://vault:7080"


def _make_contract(allowed_secrets: list[str] | None = None) -> ExecutionContract:
    return ExecutionContract(
        run_id="a" * 32,
        agent_slug="test_agent",
        tenant_id="default",
        allowed_secrets=allowed_secrets or [],
        max_wall_clock_seconds=90,
        agent_definition_hash="0" * 64,
    )


def _env(monkeypatch: pytest.MonkeyPatch, contract: ExecutionContract | None = None, **kw) -> dict[str, str]:
    from backend.config import settings

    monkeypatch.setattr(settings, "vault_proxy_url", _VAULT)
    return _build_subprocess_env(contract or _make_contract(), "run-1", "scope-jwt", **kw)


# ── Base env ─────────────────────────────────────────────────────────────────


def test_base_env_has_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _env(monkeypatch)
    assert not {k for k in env if k not in _ALLOWED and _FORBIDDEN.search(k)}


def test_subprocess_env_allowed_keys_are_present(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _env(monkeypatch)
    required = {
        "PATH", "HTTPS_PROXY", "NO_PROXY", "NODE_USE_ENV_PROXY",
        "AGD_SCOPE_TOKEN", "AGD_AGENT_ID", "AGD_ARTIFACT_DIR",
    }
    assert required <= set(env)
    # The MITM proxy only handles HTTPS CONNECT; HTTP_PROXY would be a dead end.
    assert "HTTP_PROXY" not in env


def test_https_proxy_carries_scope_token_as_proxy_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _env(monkeypatch)
    assert env["HTTPS_PROXY"] == "http://scope-jwt:default@vault:7080"
    assert env["AGD_SCOPE_TOKEN"] == "scope-jwt"


def test_https_proxy_is_empty_when_vault_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.config import settings

    monkeypatch.setattr(settings, "vault_proxy_url", None)
    env = _build_subprocess_env(_make_contract(), "run-1", "scope-jwt")
    assert env["HTTPS_PROXY"] == ""


def test_ca_trust_vars_follow_ca_path(monkeypatch: pytest.MonkeyPatch) -> None:
    without = _env(monkeypatch)
    assert not any(v in without for v in _CA_VARS)

    with_ca = _env(monkeypatch, ca_path="/data/vault-ca.pem")
    assert all(with_ca[v] == "/data/vault-ca.pem" for v in _CA_VARS)


def test_subprocess_env_no_proxy_covers_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _env(monkeypatch)
    assert "127.0.0.1" in env["NO_PROXY"] and "localhost" in env["NO_PROXY"]


def test_sdk_keys_are_placeholders_never_values(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _env(monkeypatch, contract=_make_contract(["anthropic_api_key", "openai_api_key"]))
    assert env["ANTHROPIC_API_KEY"] == SDK_KEY_PLACEHOLDER
    assert env["OPENAI_API_KEY"] == SDK_KEY_PLACEHOLDER
    assert "QDRANT_API_KEY" not in env


def test_subprocess_env_does_not_inherit_parent_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-leak-canary-12345")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-leak")
    monkeypatch.setenv("INFISICAL_TOKEN", "inf-leak-canary")
    monkeypatch.setenv("HTTPS_PROXY", "http://corporate-proxy:3128")

    env = _env(monkeypatch, contract=_make_contract(["anthropic_api_key"]))

    assert env["ANTHROPIC_API_KEY"] == SDK_KEY_PLACEHOLDER
    assert "OPENAI_API_KEY" not in env
    assert "INFISICAL_TOKEN" not in env
    assert env["HTTPS_PROXY"].startswith("http://scope-jwt:")
    for v in env.values():
        assert "leak-canary" not in v and "sk-openai-leak" not in v


@pytest.mark.asyncio
async def test_builder_cannot_submit_python_even_with_vault(client, monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "vault_proxy_url", "http://vault.invalid")
    response = await client.post("/api/agents/builder/run", json={"code": "pass"})
    assert response.status_code == 410


# ── Spawned env: the runner adds nothing secret-shaped ───────────────────────


class _FakeProc:
    returncode = 0

    async def communicate(self):
        return b'{"ok": true}', b""


async def _spawn_and_capture(contract: ExecutionContract, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Drive subprocess_runner.run with a fake spawn and return the env it was given."""
    from backend.config import settings

    monkeypatch.setattr(settings, "vault_proxy_url", _VAULT)

    vault = mock.MagicMock()
    vault.mint_scope_token = mock.AsyncMock(return_value="scope-jwt")
    vault.revoke_scope_token = mock.AsyncMock()
    vault.ensure_ca_file = mock.AsyncMock(return_value=Path("/data/vault-ca.pem"))
    monkeypatch.setattr("backend.modules.vault.client.get_vault_client", lambda: vault)

    # The runner must never resolve a secret; a call here fails the test.
    def _decrypt(ref: str) -> str:
        raise AssertionError(f"runner resolved a secret: {ref}")

    monkeypatch.setattr("backend.config.decrypt_value", _decrypt)

    captured: dict[str, str] = {}

    async def _fake_exec(*_args, **kwargs):
        captured.update(kwargs["env"])
        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    result = await subprocess_runner.run("agent.py", contract)
    assert result == {"ok": True}
    vault.revoke_scope_token.assert_awaited_once_with("scope-jwt")
    vault.ensure_ca_file.assert_awaited_once()
    return captured


@pytest.mark.asyncio
async def test_spawned_env_has_brokered_egress_and_no_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-parent-canary")
    monkeypatch.setenv("INFISICAL_TOKEN", "inf-parent-canary")

    env = await _spawn_and_capture(_make_contract(["anthropic_api_key"]), monkeypatch)

    assert env["HTTPS_PROXY"] == "http://scope-jwt:default@vault:7080"
    assert "HTTP_PROXY" not in env
    assert env["SSL_CERT_FILE"] == str(Path("/data/vault-ca.pem"))
    assert env["ANTHROPIC_API_KEY"] == SDK_KEY_PLACEHOLDER
    assert "OPENAI_API_KEY" not in env
    assert "INFISICAL_TOKEN" not in env
    secret_shaped = {k for k in env if k not in _ALLOWED and _FORBIDDEN.search(k)}
    assert secret_shaped == {"ANTHROPIC_API_KEY"}
    for v in env.values():
        assert "parent-canary" not in v and "sk-" not in v


@pytest.mark.asyncio
async def test_spawned_env_without_allowed_secrets_has_no_sdk_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-parent-canary")

    env = await _spawn_and_capture(_make_contract([]), monkeypatch)

    assert not {k for k in env if k not in _ALLOWED and _FORBIDDEN.search(k)}
    assert "sk-ant-parent-canary" not in env.values()


@pytest.mark.asyncio
async def test_missing_proxy_ca_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.config import settings
    from backend.modules.vault.client import VaultUnavailable

    monkeypatch.setattr(settings, "vault_proxy_url", _VAULT)
    vault = mock.MagicMock()
    vault.mint_scope_token = mock.AsyncMock(return_value="scope-jwt")
    vault.revoke_scope_token = mock.AsyncMock()
    vault.ensure_ca_file = mock.AsyncMock(side_effect=VaultUnavailable("vault_mitm_disabled"))
    monkeypatch.setattr("backend.modules.vault.client.get_vault_client", lambda: vault)

    spawned = mock.AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawned)

    with pytest.raises(VaultUnavailable):
        await subprocess_runner.run("agent.py", _make_contract(["anthropic_api_key"]))
    spawned.assert_not_awaited()
