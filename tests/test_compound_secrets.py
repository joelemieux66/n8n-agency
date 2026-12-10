"""Tests for compound secrets — typed multi-field entries in secrets.json.

Covers storage round-trip, $NAME.field resolution, legacy coexistence, and
the programmatic get_secret_field() helper.
"""

import json


class TestCompoundStorageRoundTrip:
    def test_compound_entry_persists(self, tmp_data_dir):
        from backend.config import (
            encrypt_value,
            load_secrets,
            save_secrets,
        )

        save_secrets({
            "CW_PROD": {
                "type": "connectwise_manage",
                "fields": {
                    "siteUrl":    encrypt_value("https://cw.example.com"),
                    "companyId":  encrypt_value("acme"),
                    "publicKey":  encrypt_value("pub-abc"),
                    "privateKey": encrypt_value("priv-xyz"),
                    "clientId":   encrypt_value("client-123"),
                },
            },
        })
        loaded = load_secrets()
        assert loaded["CW_PROD"]["type"] == "connectwise_manage"
        assert set(loaded["CW_PROD"]["fields"].keys()) == {
            "siteUrl", "companyId", "publicKey", "privateKey", "clientId",
        }

    def test_legacy_and_compound_coexist(self, tmp_data_dir):
        from backend.config import encrypt_value, load_secrets, save_secrets

        save_secrets({
            "ANTHROPIC_KEY": encrypt_value("sk-ant-123"),
            "CW_PROD": {
                "type": "connectwise_manage",
                "fields": {"publicKey": encrypt_value("pub-abc")},
            },
        })
        loaded = load_secrets()
        assert isinstance(loaded["ANTHROPIC_KEY"], str)
        assert isinstance(loaded["CW_PROD"], dict)


class TestDottedResolution:
    def test_dotted_ref_returns_field(self, tmp_data_dir):
        from backend.config import decrypt_value, encrypt_value, save_secrets

        save_secrets({
            "CW_PROD": {
                "type": "connectwise_manage",
                "fields": {
                    "publicKey":  encrypt_value("pub-abc"),
                    "privateKey": encrypt_value("priv-xyz"),
                },
            },
        })
        assert decrypt_value("$CW_PROD.publicKey") == "pub-abc"
        assert decrypt_value("$CW_PROD.privateKey") == "priv-xyz"

    def test_dotted_ref_missing_field_returns_empty(self, tmp_data_dir):
        from backend.config import decrypt_value, encrypt_value, save_secrets

        save_secrets({
            "CW_PROD": {
                "type": "connectwise_manage",
                "fields": {"publicKey": encrypt_value("pub-abc")},
            },
        })
        assert decrypt_value("$CW_PROD.doesNotExist") == ""

    def test_dotted_ref_against_legacy_returns_empty(self, tmp_data_dir):
        from backend.config import decrypt_value, encrypt_value, save_secrets

        save_secrets({"ANTHROPIC_KEY": encrypt_value("sk-ant-123")})
        # Legacy string has no subfields.
        assert decrypt_value("$ANTHROPIC_KEY.value") == ""

    def test_bare_ref_on_compound_returns_json(self, tmp_data_dir):
        from backend.config import decrypt_value, encrypt_value, save_secrets

        save_secrets({
            "CW_PROD": {
                "type": "connectwise_manage",
                "fields": {
                    "publicKey":  encrypt_value("pub-abc"),
                    "privateKey": encrypt_value("priv-xyz"),
                },
            },
        })
        result = decrypt_value("$CW_PROD")
        parsed = json.loads(result)
        assert parsed == {"publicKey": "pub-abc", "privateKey": "priv-xyz"}

    def test_bare_ref_on_legacy_still_works(self, tmp_data_dir):
        from backend.config import decrypt_value, encrypt_value, save_secrets

        save_secrets({"ANTHROPIC_KEY": encrypt_value("sk-ant-123")})
        assert decrypt_value("$ANTHROPIC_KEY") == "sk-ant-123"

    def test_dotted_missing_secret_returns_ref_literal(self, tmp_data_dir):
        """Parity with bare $NAME behavior: unresolved refs come back as name."""
        from backend.config import decrypt_value, save_secrets

        save_secrets({})
        assert decrypt_value("$NOPE.field") == "NOPE.field"


class TestGetSecretField:
    def test_happy_path(self, tmp_data_dir):
        from backend.config import encrypt_value, get_secret_field, save_secrets

        save_secrets({
            "CW_PROD": {
                "type": "connectwise_manage",
                "fields": {"publicKey": encrypt_value("pub-abc")},
            },
        })
        assert get_secret_field("CW_PROD", "publicKey") == "pub-abc"

    def test_missing_secret(self, tmp_data_dir):
        from backend.config import get_secret_field, save_secrets

        save_secrets({})
        assert get_secret_field("NOPE", "publicKey") == ""

    def test_legacy_string_returns_empty(self, tmp_data_dir):
        from backend.config import encrypt_value, get_secret_field, save_secrets

        save_secrets({"ANTHROPIC_KEY": encrypt_value("sk-ant-123")})
        assert get_secret_field("ANTHROPIC_KEY", "value") == ""

    def test_missing_field(self, tmp_data_dir):
        from backend.config import encrypt_value, get_secret_field, save_secrets

        save_secrets({
            "CW_PROD": {
                "type": "connectwise_manage",
                "fields": {"publicKey": encrypt_value("pub-abc")},
            },
        })
        assert get_secret_field("CW_PROD", "privateKey") == ""


class TestPromoteToSecretCoexistence:
    def test_promote_skips_compound_collision(self, tmp_data_dir):
        """promote_to_secret must not try to decrypt a compound dict as a string."""
        from backend.config import encrypt_value, load_secrets, promote_to_secret, save_secrets

        # Seed a compound at the name promote_to_secret would pick first.
        save_secrets({
            "ANTHROPIC_KEY": {
                "type": "api_key",
                "fields": {"value": encrypt_value("sk-existing")},
            },
        })
        ref = promote_to_secret("sk-new-value", prefix="ANTHROPIC_KEY")
        # Should land on ANTHROPIC_KEY_2, not collide with the compound.
        assert ref == "$ANTHROPIC_KEY_2"
        stored = load_secrets()
        assert "ANTHROPIC_KEY_2" in stored
        assert isinstance(stored["ANTHROPIC_KEY"], dict)
