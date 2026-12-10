"""The secrets store and secret scopes as rows in Postgres (issue #30). Values here are throwaway."""

import json
from datetime import datetime, timezone

import pytest

from backend import config, state_store


async def _raw(db, table):
    return {r["key"]: r["value_json"] for r in await db.fetch(f"SELECT key, value_json FROM {table}")}


async def test_a_secret_is_one_row_and_stays_encrypted(test_db, tmp_data_dir, monkeypatch):
    monkeypatch.delenv("THROWAWAY_ONE", raising=False)
    assert config.set_secret("THROWAWAY_ONE", "throwaway-value-1") == "$THROWAWAY_ONE"
    monkeypatch.delenv("THROWAWAY_ONE", raising=False)
    raw = await _raw(test_db, "secret_store")
    assert set(raw) == {"THROWAWAY_ONE"}
    assert json.loads(raw["THROWAWAY_ONE"]).startswith("fernet:")
    assert "throwaway-value-1" not in raw["THROWAWAY_ONE"]
    assert config.has_secret("THROWAWAY_ONE") and not config.has_secret("NOPE")
    assert config.decrypt_value("$THROWAWAY_ONE") == "throwaway-value-1"
    assert not (tmp_data_dir / "secrets.json").exists()


async def test_compound_secret_fields_resolve_from_the_row(test_db, tmp_data_dir):
    stored = config.load_secrets()
    stored["THROWAWAY_PAIR"] = {"type": "custom", "fields": {
        "user": config.encrypt_value("throwaway-user"), "pass": config.encrypt_value("throwaway-pass")}}
    config.save_secrets(stored)
    raw = (await _raw(test_db, "secret_store"))["THROWAWAY_PAIR"]
    assert "throwaway-user" not in raw and "throwaway-pass" not in raw
    assert config.get_secret_field("THROWAWAY_PAIR", "pass") == "throwaway-pass"
    assert config.decrypt_value("$THROWAWAY_PAIR.user") == "throwaway-user"
    assert config.decrypt_value("$THROWAWAY_PAIR.missing") == ""
    assert config.resolve_ref("$NOT_STORED_ANYWHERE") == "$NOT_STORED_ANYWHERE"


async def test_two_saves_of_different_secrets_both_survive(test_db, tmp_data_dir):
    """Load, add one name, save, from two requests at once: neither write is lost."""
    first, second = config.load_secrets(), config.load_secrets()
    first["THROWAWAY_A"] = config.encrypt_value("a")
    second["THROWAWAY_B"] = config.encrypt_value("b")
    config.save_secrets(first)
    config.save_secrets(second)
    assert set(config.load_secrets()) == {"THROWAWAY_A", "THROWAWAY_B"}


async def test_deleting_a_secret_removes_its_row_only(test_db, tmp_data_dir):
    config.set_secret("THROWAWAY_A", "a")
    config.set_secret("THROWAWAY_B", "b")
    stored = config.load_secrets()
    config.set_secret("THROWAWAY_C", "c")
    del stored["THROWAWAY_A"]
    config.save_secrets(stored)
    assert set(await _raw(test_db, "secret_store")) == {"THROWAWAY_B", "THROWAWAY_C"}


async def test_promote_reuses_a_name_holding_the_same_value(test_db, tmp_data_dir, monkeypatch):
    for name in ("N8N_KEY_LAB", "N8N_KEY_LAB_2"):
        monkeypatch.delenv(name, raising=False)
    assert config.promote_to_secret("throwaway-key", prefix="N8N_KEY", context="lab") == "$N8N_KEY_LAB"
    assert config.promote_to_secret("throwaway-key", prefix="N8N_KEY", context="lab") == "$N8N_KEY_LAB"
    assert config.promote_to_secret("another-throwaway", prefix="N8N_KEY", context="lab") == "$N8N_KEY_LAB_2"
    assert set(await _raw(test_db, "secret_store")) == {"N8N_KEY_LAB", "N8N_KEY_LAB_2"}
    for name in ("N8N_KEY_LAB", "N8N_KEY_LAB_2"):
        monkeypatch.delenv(name, raising=False)


async def test_inline_keys_move_into_the_secret_rows_at_boot(test_db, tmp_data_dir, monkeypatch):
    monkeypatch.delenv("N8N_KEY_LAB", raising=False)
    config.add_instance({"id": "a", "name": "lab", "url": "http://a.test", "api_key": "throwaway-key"})
    config.migrate_inline_to_secrets()
    monkeypatch.delenv("N8N_KEY_LAB", raising=False)
    assert config.get_instance_by_id("a")["api_key"] == "$N8N_KEY_LAB"
    assert config.decrypt_value("$N8N_KEY_LAB") == "throwaway-key"
    assert config.load_config()["_migrations"] == {"inline_to_secrets_v1": True}
    raw = await test_db.fetch("SELECT value_json FROM n8n_instances UNION ALL SELECT value_json FROM secret_store")
    assert not any("throwaway-key" in r["value_json"] for r in raw)


async def test_scopes_are_rows_and_an_empty_scope_is_no_row(test_db, tmp_data_dir):
    scopes = config.load_secret_scopes()
    scopes["A"] = ["inst_1", "inst_2"]
    scopes["B"] = []
    config.save_secret_scopes(scopes)
    assert await _raw(test_db, "secret_scopes") == {"A": '["inst_1", "inst_2"]'}
    assert config.get_allowed_instances("A") == ["inst_1", "inst_2"]
    assert config.is_secret_allowed_on_instance("A", "inst_1") and not config.is_secret_allowed_on_instance("A", "x")
    assert config.is_secret_allowed_on_instance("B", "anything")
    other = config.load_secret_scopes()
    other["C"] = ["inst_3"]
    scopes.pop("A")
    config.save_secret_scopes(scopes)
    config.save_secret_scopes(other)
    assert config.load_secret_scopes() == {"C": ["inst_3"]}


async def test_secret_files_are_imported_once_and_archived(test_db, tmp_data_dir):
    entry = config.encrypt_value("throwaway-imported")
    (tmp_data_dir / "secrets.json").write_text(json.dumps({"THROWAWAY_OLD": entry}))
    (tmp_data_dir / "secret_scope.json").write_text(json.dumps({"THROWAWAY_OLD": ["inst_1"]}))
    done = state_store.run_imports()
    assert (done["secrets.json"], done["secret_scope.json"]) == (1, 1)
    # The row holds the same ciphertext the file held.
    assert json.loads((await _raw(test_db, "secret_store"))["THROWAWAY_OLD"]) == entry
    assert config.decrypt_value("$THROWAWAY_OLD") == "throwaway-imported"
    assert config.get_allowed_instances("THROWAWAY_OLD") == ["inst_1"]
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    names = sorted(p.name for p in tmp_data_dir.iterdir() if p.name.startswith("secret"))
    assert names == [f"secret_scope.json.imported-{stamp}", f"secrets.json.imported-{stamp}"]
    assert "secrets.json" not in state_store.run_imports()


async def test_an_unreadable_secrets_file_fails_the_import(test_db, tmp_data_dir):
    path = tmp_data_dir / "secrets.json"
    path.write_text('["not", "an", "object"]')
    with pytest.raises(ValueError):
        state_store.run_imports()
    assert path.exists()
    assert await _raw(test_db, "secret_store") == {}


def test_unbound_secrets_use_the_files(tmp_data_dir, monkeypatch):
    monkeypatch.delenv("THROWAWAY_FILE", raising=False)
    config.set_secret("THROWAWAY_FILE", "throwaway-file-value")
    monkeypatch.delenv("THROWAWAY_FILE", raising=False)
    on_disk = json.loads((tmp_data_dir / "secrets.json").read_text())
    assert on_disk["THROWAWAY_FILE"].startswith("fernet:")
    assert config.decrypt_value("$THROWAWAY_FILE") == "throwaway-file-value"
    config.save_secret_scopes({"THROWAWAY_FILE": ["inst_1"], "OTHER": []})
    assert json.loads((tmp_data_dir / "secret_scope.json").read_text()) == {"THROWAWAY_FILE": ["inst_1"]}
    (tmp_data_dir / "secrets.json").write_text("{broken")
    assert config.load_secrets() == {}
    assert config.decrypt_value("$THROWAWAY_FILE") == "THROWAWAY_FILE"
