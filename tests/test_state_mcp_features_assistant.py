"""MCP servers, feature switches and assistant config as rows in Postgres (issue #30)."""

import json

import pytest

from backend import config, features
from backend.modules.assistant import mcp_client


async def _rows(db, table):
    return {r["key"]: json.loads(r["value_json"]) for r in await db.fetch(f"SELECT key, value_json FROM {table}")}


# ── MCP servers ───────────────────────────────────────────────────────────────


async def test_an_mcp_server_is_one_row_with_its_token_encrypted(test_db, tmp_data_dir):
    mcp_client.put_mcp_server({"id": "m1", "name": "kb", "url": "http://kb.test",
                               "token": config.encrypt_value("throwaway-token")})
    mcp_client.put_mcp_server({"id": "m2", "name": "psa", "url": "http://psa.test", "token": "$PSA_TOKEN"})
    raw = await test_db.fetch("SELECT key, value_json FROM mcp_servers ORDER BY pos")
    assert [r["key"] for r in raw] == ["m1", "m2"]
    assert not any("throwaway-token" in r["value_json"] for r in raw)
    assert [s["id"] for s in mcp_client.get_mcp_servers()] == ["m1", "m2"]
    assert mcp_client._resolve_server(mcp_client.get_mcp_servers()[0])["token"] == "throwaway-token"


async def test_changing_one_server_leaves_the_others_alone(test_db, tmp_data_dir):
    mcp_client.save_mcp_servers([{"id": "m1", "name": "kb"}, {"id": "m2", "name": "psa"}])
    stale = mcp_client.get_mcp_servers()
    assert mcp_client.change_mcp_server("m2", {"enabled": False}) is True
    assert mcp_client.change_mcp_server("nope", {"enabled": False}) is False
    # A second writer holding the older list flips a field on m1 only.
    assert mcp_client.change_mcp_server("m1", {"knowledge_enabled": True}) is True
    assert stale[1].get("enabled") is None
    rows = await _rows(test_db, "mcp_servers")
    assert rows == {"m1": {"id": "m1", "name": "kb", "knowledge_enabled": True},
                    "m2": {"id": "m2", "name": "psa", "enabled": False}}
    assert await mcp_client.remove_server("m1") is True
    assert await mcp_client.remove_server("m1") is False
    assert [s["id"] for s in mcp_client.get_mcp_servers()] == ["m2"]


async def test_mcp_routes_write_single_rows(install_admin_client, test_db):
    client = install_admin_client
    mcp_client.save_mcp_servers([{"id": "m1", "name": "kb", "url": "http://kb.test", "enabled": True},
                                 {"id": "m2", "name": "psa", "url": "http://psa.test", "enabled": True}])
    before = (await test_db.fetch("SELECT version FROM state_versions WHERE store = 'mcp_servers'"))[0]["version"]
    r = await client.put("/api/mcp/servers/m1", json={"name": "kb2", "enabled": False, "instances": ["a"]})
    assert r.status_code == 200, r.text
    r = await client.put("/api/knowledge/connectors/m2", json={"knowledge_enabled": True})
    assert r.status_code == 200, r.text
    assert (await client.put("/api/mcp/servers/zz", json={"enabled": True})).status_code == 404
    rows = await _rows(test_db, "mcp_servers")
    assert (rows["m1"]["name"], rows["m1"]["enabled"], rows["m1"]["instances"]) == ("kb2", False, ["a"])
    assert rows["m2"]["knowledge_enabled"] is True and rows["m2"]["name"] == "psa"
    after = (await test_db.fetch("SELECT version FROM state_versions WHERE store = 'mcp_servers'"))[0]["version"]
    assert after == before + 2


# ── Features ──────────────────────────────────────────────────────────────────


async def test_each_feature_switch_is_its_own_row(test_db, tmp_data_dir):
    features.set_state(profile="msp")
    features.set_state(override={"codelab": False})
    features.set_state(override={"agents": True})
    assert await _rows(test_db, "feature_flags") == {
        "profile": "msp", "overrides.codelab": False, "overrides.agents": True}
    assert features.profile_id() == "msp"
    assert features.overrides() == {"codelab": False, "agents": True}
    features.set_state(override={"codelab": None})
    assert set(await _rows(test_db, "feature_flags")) == {"profile", "overrides.agents"}
    features.set_state(profile="agency", reset_overrides=True)
    assert await _rows(test_db, "feature_flags") == {"profile": "agency"}


async def test_a_refused_feature_change_writes_nothing(test_db, tmp_data_dir):
    features.set_state(override={"codelab": False})
    with pytest.raises(ValueError):
        features.set_state(profile="nope")
    with pytest.raises(ValueError):
        features.set_state(override={"agents": False, "no_such_feature": True})
    assert await _rows(test_db, "feature_flags") == {"overrides.codelab": False}


async def test_feature_state_follows_another_process(test_db, tmp_data_dir):
    from backend import state_store

    other = state_store.RowStore("features", "feature_flags", file=config.features_store._file)
    try:
        assert features.enabled("codelab") is True
        other.put("overrides.codelab", False)
        state_store.sync()
        assert features.enabled("codelab") is False
    finally:
        other.unregister()


async def test_legacy_feature_overrides_carry_over_into_rows(test_db, tmp_data_dir):
    config.settings_store.put("feature_overrides", {"dashboard_mcp": False, "log_streaming": True})
    assert features.carry_legacy_overrides() == ["dashboard_mcp"]
    assert await _rows(test_db, "feature_flags") == {"overrides.dashboard_mcp": False}
    assert features.carry_legacy_overrides() == []
    assert config.settings_store.get("_migrations")[features.LEGACY_MARKER] is True


# ── Assistant config ──────────────────────────────────────────────────────────


async def test_assistant_settings_are_one_row_per_key(install_admin_client, test_db):
    client = install_admin_client
    r = await client.post("/api/assistant/config", json={
        "provider": "openrouter", "model": "m1", "api_key": "throwaway-llm-key", "ollama_url": "http://o.test",
        "qdrant_url": "", "qdrant_collection": "", "system_prompt": "", "fallback_provider": "",
        "fallback_model": "", "fallback_api_key": "",
    })
    assert r.status_code == 200, r.text
    raw = await test_db.fetch("SELECT key, value_json FROM assistant_settings")
    stored = {row["key"]: json.loads(row["value_json"]) for row in raw}
    assert stored["provider"] == "openrouter" and stored["model"] == "m1"
    assert stored["api_key"].startswith("fernet:")
    assert not any("throwaway-llm-key" in row["value_json"] for row in raw)
    assert config.decrypt_value(config.assistant_config()["api_key"]) == "throwaway-llm-key"

    # Saving the jobs writes the jobs row and nothing else.
    versions = {row["key"]: row["updated_at"] for row in await test_db.fetch(
        "SELECT key, updated_at FROM assistant_settings")}
    r = await client.post("/api/assistant/jobs", json={"jobs": {"triage": {"provider": "anthropic", "model": "m2"}}})
    assert r.status_code == 200, r.text
    after = await _rows(test_db, "assistant_settings")
    assert after["jobs"]["triage"]["model"] == "m2"
    assert set(after) == set(versions) | {"jobs"}
    assert config.load_config()["assistant"]["provider"] == "openrouter"


async def test_two_assistant_writers_keep_each_others_keys(test_db, tmp_data_dir):
    config.write_assistant({"provider": "openrouter", "model": "m1"})
    stale = config.assistant_config()
    config.write_assistant({"jobs": {"triage": {"model": "m2"}}})
    config.write_assistant({"model": "m3"})
    assert stale == {"provider": "openrouter", "model": "m1"}
    assert config.assistant_config() == {"provider": "openrouter", "model": "m3",
                                         "jobs": {"triage": {"model": "m2"}}}


def test_unbound_features_and_assistant_use_config_json(tmp_data_dir):
    features.set_state(profile="msp", override={"codelab": False})
    config.write_assistant({"provider": "ollama"})
    mcp_client.put_mcp_server({"id": "m1", "name": "kb"})
    on_disk = json.loads((tmp_data_dir / "config.json").read_text())
    assert on_disk["features"] == {"profile": "msp", "overrides": {"codelab": False}}
    assert on_disk["assistant"] == {"provider": "ollama"}
    assert on_disk["mcp_servers"] == [{"id": "m1", "name": "kb"}]
