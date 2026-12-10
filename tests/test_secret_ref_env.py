"""A `$NAME` reference never resolves the app's own configuration from the environment (#14).

Provider keys in the environment still resolve. The secrets store is not affected.
"""

from __future__ import annotations

import json

import pytest

from backend import config

BLOCKED = ["DATABASE_URL", "SECRET_KEY", "AGD_ADMIN_TOKEN", "AGD_OTEL_TOKEN", "POSTGRES_PASSWORD", "PGPASSWORD",
           "INFISICAL_CLIENT_SECRET", "AWS_SECRET_ACCESS_KEY", "KUBECONFIG", "LLM_API_KEY", "SEARCH_API_KEY"]


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "secrets.json"
    monkeypatch.setattr(config, "SECRETS_FILE", path)
    monkeypatch.delenv("AGD_SECRET_ENV_ALLOW", raising=False)
    return path


@pytest.mark.parametrize("name", BLOCKED)
def test_process_configuration_does_not_resolve_from_env(store, monkeypatch, name):
    monkeypatch.setenv(name, "process-secret")
    assert not config.env_ref_allowed(name)
    assert config._resolve_secret_ref(name) == name
    assert config.decrypt_value(f"${name}") == name
    assert config.resolve_ref(f"${name}") == f"${name}"


def test_provider_keys_still_resolve_from_env(store, monkeypatch):
    for name in ("OPENROUTER_KEY", "ANTHROPIC_ADMIN_KEY", "VOYAGE_API_KEY", "PGO_N8N_API_KEY"):
        monkeypatch.setenv(name, "provider-key")
        assert config.env_ref_allowed(name)
        assert config.decrypt_value(f"${name}") == "provider-key"
        assert config.resolve_ref(f"${name}") == "provider-key"


def test_the_store_still_answers_for_a_blocked_name(store, monkeypatch):
    monkeypatch.setenv("AGD_ADMIN_TOKEN", "process-secret")
    store.write_text(json.dumps({"AGD_ADMIN_TOKEN": config.encrypt_value("stored-on-purpose")}))
    assert config.decrypt_value("$AGD_ADMIN_TOKEN") == "stored-on-purpose"


def test_allow_list_reopens_a_name(store, monkeypatch):
    monkeypatch.setenv("AWS_BEDROCK_KEY", "bedrock")
    assert config.decrypt_value("$AWS_BEDROCK_KEY") == "AWS_BEDROCK_KEY"
    monkeypatch.setenv("AGD_SECRET_ENV_ALLOW", "OTHER, AWS_BEDROCK_KEY")
    assert config.decrypt_value("$AWS_BEDROCK_KEY") == "bedrock"


def test_llm_cost_resolver_follows_the_same_rule(store, monkeypatch):
    from backend.modules.llm_cost.providers.base import resolve_secret

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db")
    monkeypatch.setenv("OPENAI_ADMIN_KEY", "admin-key")
    assert resolve_secret("$DATABASE_URL") is None
    assert resolve_secret("$OPENAI_ADMIN_KEY") == "admin-key"
