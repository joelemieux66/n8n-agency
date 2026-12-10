"""The credential push can read its value from Infisical instead of the local store."""

import asyncio

import pytest
from fastapi import HTTPException


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture
def inf(monkeypatch):
    from backend.modules.admin import infisical_client

    async def fake_list(env="", path=""):
        fake_list.seen = (env, path)
        return [{"secretKey": "OPENAI_KEY", "secretValue": "sk-test"}, {"secretKey": "EMPTY", "secretValue": ""}]

    monkeypatch.setattr(infisical_client, "is_configured", lambda: True)
    monkeypatch.setattr(infisical_client, "list_secrets", fake_list)
    return fake_list


def test_reads_value_and_passes_env_and_path(inf):
    from backend.modules.n8n_credentials.router import _resolve_infisical

    assert _run(_resolve_infisical("$OPENAI_KEY", "dev", "/n8n")) == "sk-test"
    assert inf.seen == ("dev", "/n8n")


def test_missing_and_empty_are_errors(inf):
    from backend.modules.n8n_credentials.router import _resolve_infisical

    with pytest.raises(HTTPException) as e:
        _run(_resolve_infisical("NOPE"))
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        _run(_resolve_infisical("EMPTY"))
    assert e.value.status_code == 500


def test_not_configured(monkeypatch):
    from backend.modules.admin import infisical_client
    from backend.modules.n8n_credentials.router import _resolve_infisical

    monkeypatch.setattr(infisical_client, "is_configured", lambda: False)
    with pytest.raises(HTTPException) as e:
        _run(_resolve_infisical("OPENAI_KEY"))
    assert e.value.status_code == 503


def test_mirror_key_keeps_sources_apart():
    from backend.modules.n8n_credentials.router import MirrorItem, _mirror_key

    assert _mirror_key(MirrorItem(secret_name="OPENAI_KEY", credential_type="openAiApi")) == "OPENAI_KEY"
    item = MirrorItem(secret_name="$OPENAI_KEY", credential_type="openAiApi", source="infisical")
    assert _mirror_key(item) == "infisical:OPENAI_KEY"


def test_header_auth_puts_the_secret_in_value_not_name():
    from backend.modules.n8n_credentials.mappings import detect_secret_field

    schema = {"properties": {"name": {"type": "string"}, "value": {"type": "string"}}, "required": ["name", "value"]}
    assert detect_secret_field(schema) == "value"
