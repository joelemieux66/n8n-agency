"""Tests for backend.config — encryption, instance management, config I/O."""

import json
import os
from unittest.mock import patch


class TestEncryption:
    """Test encrypt_value / decrypt_value round-trip."""

    def test_encrypt_decrypt_roundtrip(self, tmp_data_dir):
        from backend.config import decrypt_value, encrypt_value

        plaintext = "my-secret-api-key-12345"
        encrypted = encrypt_value(plaintext)
        # New format is fernet: (AES-128-CBC + HMAC-SHA256). Legacy enc: is
        # read-only on decrypt; never produced by encrypt_value anymore.
        assert encrypted.startswith("fernet:")
        assert encrypted != plaintext
        decrypted = decrypt_value(encrypted)
        assert decrypted == plaintext

    def test_encrypt_skips_empty_string(self, tmp_data_dir):
        from backend.config import encrypt_value

        assert encrypt_value("") == ""

    def test_encrypt_skips_dollar_ref(self, tmp_data_dir):
        from backend.config import encrypt_value

        assert encrypt_value("$MY_SECRET") == "$MY_SECRET"

    def test_encrypt_skips_already_encrypted(self, tmp_data_dir):
        from backend.config import encrypt_value

        # Both legacy enc: and current fernet: pass through unchanged so
        # callers can re-save without double-wrapping.
        val = "enc:already-encrypted"
        assert encrypt_value(val) == val
        val2 = "fernet:already-encrypted"
        assert encrypt_value(val2) == val2

    def test_decrypt_plaintext_passthrough(self, tmp_data_dir):
        from backend.config import decrypt_value

        assert decrypt_value("not-encrypted") == "not-encrypted"

    def test_decrypt_empty_passthrough(self, tmp_data_dir):
        from backend.config import decrypt_value

        assert decrypt_value("") == ""

    def test_decrypt_dollar_ref_env(self, tmp_data_dir):
        from backend.config import decrypt_value

        with patch.dict(os.environ, {"TEST_KEY_ABC": "resolved-value"}):
            assert decrypt_value("$TEST_KEY_ABC") == "resolved-value"

    def test_decrypt_dollar_ref_secrets_store(self, tmp_data_dir):
        from backend.config import decrypt_value, encrypt_value

        # Write a secret to the secrets store
        secrets_file = tmp_data_dir / "secrets.json"
        encrypted_val = encrypt_value("secret-from-store")
        secrets_file.write_text(json.dumps({"STORE_KEY": encrypted_val}))

        # Remove from env to force secrets store lookup
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STORE_KEY", None)
            result = decrypt_value("$STORE_KEY")
            assert result == "secret-from-store"

    def test_decrypt_corrupted_returns_as_is(self, tmp_data_dir):
        from backend.config import decrypt_value

        corrupted = "enc:not-valid-base64!!!"
        result = decrypt_value(corrupted)
        assert result == corrupted

    def test_encrypt_different_salts(self, tmp_data_dir):
        from backend.config import encrypt_value

        enc1 = encrypt_value("same-value")
        enc2 = encrypt_value("same-value")
        # Different salts produce different ciphertexts
        assert enc1 != enc2


class TestConfigIO:
    """Test load_config / save_config."""

    def test_load_empty_config(self, tmp_data_dir):
        from backend.config import load_config

        config = load_config()
        assert config == {}

    def test_save_and_load(self, tmp_data_dir):
        from backend.config import load_config, save_config

        save_config({"theme": "cyberpunk", "instances": []})
        config = load_config()
        assert config["theme"] == "cyberpunk"
        assert config["instances"] == []

    def test_load_missing_file(self, tmp_data_dir):
        from backend.config import load_config

        config_file = tmp_data_dir / "config.json"
        config_file.unlink()
        assert load_config() == {}


class TestInstanceManagement:
    """Test multi-instance CRUD operations."""

    def test_add_instance(self, tmp_data_dir, sample_instance):
        from backend.config import add_instance, get_active_instance_id, get_instances

        add_instance(sample_instance.copy())
        instances = get_instances()
        assert len(instances) == 1
        assert instances[0]["name"] == "test-n8n"
        # First instance should be set as active
        assert get_active_instance_id() == "inst_test001"

    def test_add_instance_encrypts_api_key(self, tmp_data_dir, sample_instance):
        from backend.config import add_instance, get_instances

        add_instance(sample_instance.copy())
        instances = get_instances()
        # New Fernet format is "fernet:" prefix.
        assert instances[0]["api_key"].startswith("fernet:")

    def test_update_instance(self, tmp_data_dir, sample_instance):
        from backend.config import add_instance, get_instances, update_instance

        add_instance(sample_instance.copy())
        result = update_instance("inst_test001", {"name": "renamed-n8n"})
        assert result is True
        instances = get_instances()
        assert instances[0]["name"] == "renamed-n8n"

    def test_update_instance_not_found(self, tmp_data_dir):
        from backend.config import update_instance

        assert update_instance("nonexistent", {"name": "x"}) is False

    def test_add_instance_encrypts_owner_password(self, tmp_data_dir, sample_instance):
        from backend.config import add_instance, decrypt_value, get_instances

        inst = sample_instance.copy()
        inst["owner_email"] = "tester@beta.local"
        inst["owner_password"] = "BetaTester!23"
        add_instance(inst)
        stored = get_instances()[0]
        assert stored["owner_email"] == "tester@beta.local"
        # Plaintext must not be on disk; decryption round-trips.
        assert stored["owner_password"].startswith("fernet:")
        assert decrypt_value(stored["owner_password"]) == "BetaTester!23"

    def test_update_instance_preserves_owner_email_on_blank(self, tmp_data_dir, sample_instance):
        """Blank owner_email/login_url on update must preserve existing values.

        A PUT that sets only login_url leaves owner_email
        blank on the body — that must not wipe the previously stored email.
        """
        from backend.config import add_instance, get_instances, update_instance

        inst = sample_instance.copy()
        inst["owner_email"] = "tester@beta.local"
        inst["owner_password"] = "Pw!23"
        inst["login_url"] = "https://original.example.com"
        add_instance(inst)

        update_instance("inst_test001", {
            "owner_email": "",
            "owner_password": "",
            "login_url": "https://updated.example.com",
        })
        stored = get_instances()[0]
        assert stored["owner_email"] == "tester@beta.local"  # preserved
        assert stored["login_url"] == "https://updated.example.com"  # rotated

        # Blank login_url likewise preserves the prior value.
        update_instance("inst_test001", {"login_url": ""})
        assert get_instances()[0]["login_url"] == "https://updated.example.com"

    def test_update_instance_rotates_owner_password(self, tmp_data_dir, sample_instance):
        from backend.config import add_instance, decrypt_value, get_instances, update_instance

        inst = sample_instance.copy()
        inst["owner_email"] = "tester@beta.local"
        inst["owner_password"] = "OldPass!23"
        add_instance(inst)
        # New password gets encrypted.
        assert update_instance("inst_test001", {"owner_password": "NewPass!99"}) is True
        stored = get_instances()[0]
        assert decrypt_value(stored["owner_password"]) == "NewPass!99"
        # Blank password on update keeps the existing one (same rule as api_key).
        assert update_instance("inst_test001", {"owner_password": ""}) is True
        stored = get_instances()[0]
        assert decrypt_value(stored["owner_password"]) == "NewPass!99"

    def test_remove_instance(self, tmp_data_dir, sample_instance):
        from backend.config import add_instance, get_instances, remove_instance

        add_instance(sample_instance.copy())
        result = remove_instance("inst_test001")
        assert result is True
        assert get_instances() == []

    def test_remove_instance_not_found(self, tmp_data_dir):
        from backend.config import remove_instance

        assert remove_instance("nonexistent") is False

    def test_remove_active_instance_switches(self, tmp_data_dir):
        from backend.config import add_instance, get_active_instance_id, remove_instance

        inst1 = {"id": "a", "name": "first", "url": "http://a", "api_key": "k1", "color": "#fff"}
        inst2 = {"id": "b", "name": "second", "url": "http://b", "api_key": "k2", "color": "#000"}
        add_instance(inst1.copy())
        add_instance(inst2.copy())
        # Active should be "a" (first added)
        assert get_active_instance_id() == "a"
        remove_instance("a")
        assert get_active_instance_id() == "b"

    def test_set_active_instance(self, tmp_data_dir):
        from backend.config import add_instance, get_active_instance_id, set_active_instance

        inst1 = {"id": "a", "name": "first", "url": "http://a", "api_key": "k1", "color": "#fff"}
        inst2 = {"id": "b", "name": "second", "url": "http://b", "api_key": "k2", "color": "#000"}
        add_instance(inst1.copy())
        add_instance(inst2.copy())
        assert set_active_instance("b") is True
        assert get_active_instance_id() == "b"

    def test_set_active_instance_not_found(self, tmp_data_dir):
        from backend.config import set_active_instance

        assert set_active_instance("nonexistent") is False

    def test_is_configured_false_when_empty(self, tmp_data_dir):
        from backend.config import is_configured

        assert is_configured() is False

    def test_is_configured_true_after_add(self, tmp_data_dir, sample_instance):
        from backend.config import add_instance, is_configured

        add_instance(sample_instance.copy())
        assert is_configured() is True

    def test_get_active_theme_default(self, tmp_data_dir):
        from backend.config import get_active_theme

        # n8n brand refresh (2026-10-09): the dark brand theme is the default.
        assert get_active_theme() == "n8n-dark"

    def test_get_active_theme_custom(self, tmp_data_dir):
        from backend.config import get_active_theme, save_config

        save_config({"theme": "n8n-light"})
        assert get_active_theme() == "n8n-light"

    def test_get_active_theme_retired(self, tmp_data_dir):
        from backend.config import get_active_theme, save_config

        # Cyberpunk was removed; its users land on the plain dark theme.
        save_config({"theme": "cyberpunk"})
        assert get_active_theme() == "default-dark"


class TestLegacyMigration:
    """Test legacy single-instance config migration."""

    def test_migrates_legacy_config(self, tmp_data_dir):
        from backend.config import get_instances, save_config

        # Write legacy format
        save_config({"n8n_url": "http://old-n8n:5678", "n8n_api_key": "old-key"})
        instances = get_instances()
        assert len(instances) == 1
        assert instances[0]["url"] == "http://old-n8n:5678"
        # Legacy keys should be cleaned up
        from backend.config import load_config
        config = load_config()
        assert "n8n_url" not in config
        assert "n8n_api_key" not in config
