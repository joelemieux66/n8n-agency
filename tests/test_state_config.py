"""The config document on state stores: instances and settings as rows in Postgres (issue #30)."""

import json
from datetime import datetime, timezone

from backend import config, state_store

INST_A = {"id": "a", "name": "A", "url": "http://a.test", "api_key": "throwaway-key-a", "color": "#ff6d5a"}
INST_B = {"id": "b", "name": "B", "url": "http://b.test", "api_key": "throwaway-key-b", "color": ""}


async def _rows(db, table):
    return {r["key"]: json.loads(r["value_json"]) for r in await db.fetch(f"SELECT key, value_json FROM {table}")}


async def test_an_instance_is_one_row_with_its_key_encrypted(test_db, tmp_data_dir):
    config.add_instance(dict(INST_A))
    config.add_instance(dict(INST_B))
    rows = await _rows(test_db, "n8n_instances")
    assert set(rows) == {"a", "b"}
    assert rows["a"]["api_key"].startswith("fernet:")
    raw = await test_db.fetch("SELECT value_json FROM n8n_instances")
    assert not any("throwaway-key" in r["value_json"] for r in raw)
    assert config.decrypt_value(config.get_instance_by_id("a")["api_key"]) == "throwaway-key-a"
    settings = await _rows(test_db, "app_settings")
    assert settings == {"setup_complete": True, "active_instance": "a"}
    # Nothing is written to the file while the stores are bound.
    assert json.loads((tmp_data_dir / "config.json").read_text()) == {}


async def test_instance_rows_carry_their_workspace(test_db, tmp_data_dir):
    from backend import workspace_records

    await workspace_records.create(test_db, org_id="default", name="Acme")
    config.add_instance(dict(INST_A))
    config.add_instance(dict(INST_B))
    assert config.set_instance_workspace("b", "ws_acme") is True
    rows = await test_db.fetch(
        "SELECT i.key, i.workspace_id, w.org_id FROM n8n_instances i JOIN workspaces w ON w.id = i.workspace_id "
        "ORDER BY i.pos")
    assert [(r["key"], r["workspace_id"], r["org_id"]) for r in rows] == [
        ("a", "default", "default"), ("b", "ws_acme", "default")]
    assert config.instance_ids_in("ws_acme") == ["b"]


async def test_instance_mutators_write_one_row(test_db, tmp_data_dir):
    config.add_instance(dict(INST_A))
    config.add_instance(dict(INST_B))
    before = (await test_db.fetch("SELECT version FROM state_versions WHERE store = 'instances'"))[0]["version"]
    assert config.update_instance("a", {"name": "A2", "api_key": ""}) is True
    assert config.set_instance_topology("a", {"mode": "queue"}, runtime="docker") is True
    assert config.update_instance("nope", {"name": "x"}) is False
    assert config.set_instance_topology("nope", None) is False
    after = (await test_db.fetch("SELECT version FROM state_versions WHERE store = 'instances'"))[0]["version"]
    assert after == before + 2
    a = config.get_instance_by_id("a")
    assert (a["name"], a["topology"], a["runtime"]) == ("A2", {"mode": "queue"}, "docker")
    assert config.decrypt_value(a["api_key"]) == "throwaway-key-a"
    assert config.get_instance_by_id("b")["name"] == "B"


async def test_removing_the_active_instance_moves_the_pointer(test_db, tmp_data_dir):
    config.add_instance(dict(INST_A))
    config.add_instance(dict(INST_B))
    assert config.get_active_instance_id() == "a"
    assert config.remove_instance("a") is True
    assert config.remove_instance("a") is False
    assert config.get_active_instance_id() == "b"
    assert [i["id"] for i in config.get_instances()] == ["b"]
    assert config.set_active_instance("gone") is False


async def test_two_saves_of_different_instances_both_survive(test_db, tmp_data_dir):
    """The lost write of issue #30: two requests load the document, each edits one instance, both save."""
    config.add_instance(dict(INST_A))
    config.add_instance(dict(INST_B))
    first, second = config.load_config(), config.load_config()
    first["instances"][0]["name"] = "A edited"
    second["instances"][1]["name"] = "B edited"
    second["theme"] = "n8n-light"
    config.save_config(first)
    config.save_config(second)
    assert [i["name"] for i in config.get_instances()] == ["A edited", "B edited"]
    assert config.get_active_theme() == "n8n-light"


async def test_two_saves_of_different_settings_both_survive(test_db, tmp_data_dir):
    first, second = config.load_config(), config.load_config()
    first["backups"] = {"enabled": True}
    second.setdefault("assistant", {})["model"] = "m1"
    config.save_config(second)
    config.save_config(first)
    doc = config.load_config()
    assert doc["backups"] == {"enabled": True} and doc["assistant"] == {"model": "m1"}


async def test_a_document_can_be_saved_twice(test_db, tmp_data_dir):
    doc = config.load_config()
    doc["theme"] = "n8n-light"
    config.save_config(doc)
    config.settings_store.put("telemetry_enabled", False)
    doc["theme"] = "n8n-dark"
    config.save_config(doc)
    assert config.load_config() == {"theme": "n8n-dark", "telemetry_enabled": False}


async def test_a_plain_dict_replaces_the_document(test_db, tmp_data_dir):
    config.add_instance(dict(INST_A))
    config.save_config({"theme": "n8n-light", "instances": [], "features": {"profile": "msp"}})
    assert config.load_config() == {"theme": "n8n-light", "features": {"profile": "msp"}}
    assert await _rows(test_db, "n8n_instances") == {}
    config.save_config({})
    assert config.load_config() == {}


async def test_the_document_round_trips_through_the_tables(test_db, tmp_data_dir):
    doc = {
        "instances": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}],
        "active_instance": "b",
        "mcp_servers": [{"id": "m1", "name": "kb", "url": "http://kb.test"}],
        "features": {"profile": "msp", "overrides": {"codelab": False, "agents": True}},
        "assistant": {"provider": "openrouter", "jobs": {"triage": {"model": "m"}}},
        "backups": {"enabled": True, "keep": 5},
        "_migrations": {"inline_to_secrets_v1": True},
    }
    config.save_config(doc)
    assert config.load_config() == doc
    assert await _rows(test_db, "feature_flags") == {
        "profile": "msp", "overrides.codelab": False, "overrides.agents": True}
    assert set(await _rows(test_db, "assistant_settings")) == {"provider", "jobs"}
    assert set(await _rows(test_db, "mcp_servers")) == {"m1"}
    assert set(await _rows(test_db, "app_settings")) == {"active_instance", "backups", "_migrations"}


async def test_a_second_process_sees_the_change(test_db, tmp_data_dir):
    """A second store object on the instances table stands in for another replica."""
    other = state_store.RowStore("instances", "n8n_instances", file=config.instances_store._file)
    try:
        assert other.all() == {}
        config.add_instance(dict(INST_A))
        state_store.sync()
        assert other.get("a")["name"] == "A"
        other.mutate("a", lambda inst: {**inst, "name": "renamed elsewhere"})
        state_store.sync()
        assert config.get_instance_by_id("a")["name"] == "renamed elsewhere"
    finally:
        other.unregister()


async def test_config_json_is_imported_once_and_archived(test_db, tmp_data_dir):
    doc = {
        "instances": [{"id": "a", "name": "A", "api_key": config.encrypt_value("throwaway-key-a")}],
        "active_instance": "a", "setup_complete": True,
        "features": {"profile": "agency", "overrides": {"codelab": False}},
        "mcp_servers": [{"id": "m1", "name": "kb"}],
        "assistant": {"provider": "ollama"},
        "theme": "n8n-light",
    }
    path = tmp_data_dir / "config.json"
    path.write_text(json.dumps(doc))
    assert state_store.run_imports()["config.json"] == 8
    assert config.load_config() == doc
    assert config.decrypt_value(config.get_instance_by_id("a")["api_key"]) == "throwaway-key-a"
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert not path.exists() and (tmp_data_dir / f"config.json.imported-{stamp}").exists()
    assert "config.json" not in state_store.run_imports()
    assert config.load_config() == doc


async def test_a_config_json_left_next_to_live_rows_is_not_read(test_db, tmp_data_dir):
    config.add_instance(dict(INST_A))
    path = tmp_data_dir / "config.json"
    path.write_text(json.dumps({"instances": [{"id": "old", "name": "Old"}]}))
    assert "config.json" not in state_store.run_imports()
    assert path.exists()
    assert [i["id"] for i in config.get_instances()] == ["a"]


def test_unbound_config_still_reads_and_writes_the_file(tmp_data_dir):
    assert not state_store.is_bound()
    config.add_instance(dict(INST_A))
    config.update_instance("a", {"name": "A2"})
    on_disk = json.loads((tmp_data_dir / "config.json").read_text())
    assert on_disk["instances"][0]["name"] == "A2" and on_disk["active_instance"] == "a"
    doc = config.load_config()
    doc["theme"] = "n8n-light"
    config.save_config(doc)
    assert json.loads((tmp_data_dir / "config.json").read_text())["theme"] == "n8n-light"
    assert [p.name for p in tmp_data_dir.iterdir() if p.name.endswith(".tmp")] == []
