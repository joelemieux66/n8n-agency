"""Tests for the admin module — users, secrets, license, config reset."""

import json
import os
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.usefixtures("install_admin_client")


class TestUserManagement:
    """Test /api/admin/users endpoints."""

    async def test_list_users_empty(self, client):
        resp = await client.get("/api/admin/users")
        assert resp.status_code == 200
        assert resp.json()["users"] == []

    async def test_create_user(self, client, sample_user):
        resp = await client.post("/api/admin/users", json=sample_user)
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["username"] == "testadmin"

    async def test_create_user_shows_in_list(self, client, sample_user):
        await client.post("/api/admin/users", json=sample_user)
        resp = await client.get("/api/admin/users")
        users = resp.json()["users"]
        assert len(users) == 1
        assert users[0]["username"] == "testadmin"
        assert users[0]["role"] == "admin"
        # Password hash must NOT be in the response
        assert "password_hash" not in users[0]
        assert "salt" not in users[0]

    async def test_create_user_invalid_role(self, client):
        resp = await client.post("/api/admin/users", json={
            "username": "bad", "password": "123456", "role": "superadmin"
        })
        assert resp.status_code == 400

    async def test_create_user_duplicate(self, client, sample_user):
        await client.post("/api/admin/users", json=sample_user)
        resp = await client.post("/api/admin/users", json=sample_user)
        assert resp.status_code == 409

    async def test_create_user_short_password(self, client):
        resp = await client.post("/api/admin/users", json={
            "username": "weak", "password": "12345", "role": "viewer"
        })
        assert resp.status_code == 400

    async def test_delete_user(self, client, sample_user):
        await client.post("/api/admin/users", json=sample_user)
        resp = await client.delete("/api/admin/users/testadmin")
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        # Verify gone
        resp = await client.get("/api/admin/users")
        assert resp.json()["users"] == []

    async def test_delete_user_not_found(self, client):
        resp = await client.delete("/api/admin/users/nonexistent")
        assert resp.status_code == 404


class TestSecretsStore:
    """Test /api/admin/secrets endpoints."""

    async def test_list_secrets_empty(self, client):
        resp = await client.get("/api/admin/secrets")
        assert resp.status_code == 200
        assert resp.json()["secrets"] == []

    async def test_create_secret(self, client):
        resp = await client.post("/api/admin/secrets", json={"name": "my_api_key", "value": "sk-test-12345678"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["name"] == "MY_API_KEY"  # Uppercased
        assert data["ref"] == "$MY_API_KEY"

    async def test_secret_stored_encrypted(self, client, test_db):
        await client.post("/api/admin/secrets", json={"name": "enc_test", "value": "plaintext-secret"})
        rows = await test_db.fetch("SELECT key, value_json FROM secret_store")
        stored = {r["key"]: json.loads(r["value_json"]) for r in rows}
        assert "ENC_TEST" in stored
        assert not any("plaintext-secret" in r["value_json"] for r in rows)
        # New Fernet format. encrypt_value skips empty / $VAR / already-encrypted
        # inputs; raw plaintext must be wrapped with "fernet:" prefix.
        assert stored["ENC_TEST"].startswith("fernet:")
        assert stored["ENC_TEST"] != "plaintext-secret"

    async def test_list_secrets_shows_hints(self, client):
        await client.post("/api/admin/secrets", json={"name": "hint_test", "value": "abcdefghijklmnop"})
        resp = await client.get("/api/admin/secrets")
        secrets = resp.json()["secrets"]
        hint_entry = next(s for s in secrets if s["name"] == "HINT_TEST")
        # Hint should be masked, not the full value
        assert hint_entry["hint"] != "abcdefghijklmnop"
        assert "..." in hint_entry["hint"]

    async def test_create_secret_empty_name(self, client):
        resp = await client.post("/api/admin/secrets", json={"name": "", "value": "val"})
        assert resp.status_code == 400

    async def test_create_secret_empty_value(self, client):
        resp = await client.post("/api/admin/secrets", json={"name": "test", "value": ""})
        assert resp.status_code == 400

    async def test_delete_secret(self, client):
        await client.post("/api/admin/secrets", json={"name": "deleteme", "value": "val123"})
        resp = await client.delete("/api/admin/secrets/DELETEME")
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    async def test_delete_secret_not_found(self, client):
        resp = await client.delete("/api/admin/secrets/NOPE")
        assert resp.status_code == 404


class TestSecretTemplates:
    """Typed/compound secret templates + API shape."""

    async def test_template_registry_endpoint(self, client):
        resp = await client.get("/api/admin/secret-templates")
        assert resp.status_code == 200
        data = resp.json()["templates"]
        # Core templates ship in the registry.
        for key in ("api_key", "oauth2_client", "connectwise_manage", "aws", "azure_ad", "custom"):
            assert key in data
        # ConnectWise has the five fields we ship.
        cw_fields = {f["name"] for f in data["connectwise_manage"]["fields"]}
        assert cw_fields == {"siteUrl", "companyId", "publicKey", "privateKey", "clientId"}

    async def test_create_compound_connectwise(self, client):
        resp = await client.post("/api/admin/secrets", json={
            "name": "cw_prod",
            "type": "connectwise_manage",
            "fields": {
                "siteUrl":    "https://cw.example.com",
                "companyId":  "acme",
                "publicKey":  "pub-abc",
                "privateKey": "priv-xyz",
                "clientId":   "client-123",
            },
        })
        assert resp.status_code == 200
        body = resp.json()
        assert body["kind"] == "compound"
        assert body["ref"] == "$CW_PROD"

    async def test_compound_listed_with_fields(self, client):
        await client.post("/api/admin/secrets", json={
            "name": "cw_prod",
            "type": "connectwise_manage",
            "fields": {"siteUrl": "https://cw.example.com", "publicKey": "pub-abc"},
        })
        resp = await client.get("/api/admin/secrets")
        items = resp.json()["secrets"]
        entry = next(s for s in items if s["name"] == "CW_PROD")
        assert entry["kind"] == "compound"
        assert entry["type"] == "connectwise_manage"
        field_names = {f["name"] for f in entry["fields"]}
        assert field_names == {"siteUrl", "publicKey"}

    async def test_compound_refs_expand_dotted(self, client):
        await client.post("/api/admin/secrets", json={
            "name": "cw_prod",
            "type": "connectwise_manage",
            "fields": {"publicKey": "pub-abc", "privateKey": "priv-xyz"},
        })
        resp = await client.get("/api/admin/secrets/refs")
        refs = {r["ref"] for r in resp.json()["refs"]}
        assert "$CW_PROD.publicKey" in refs
        assert "$CW_PROD.privateKey" in refs

    async def test_compound_unknown_template_rejected(self, client):
        resp = await client.post("/api/admin/secrets", json={
            "name": "bad", "type": "not_a_template",
            "fields": {"x": "y"},
        })
        assert resp.status_code == 400

    async def test_compound_unknown_field_rejected(self, client):
        resp = await client.post("/api/admin/secrets", json={
            "name": "cw", "type": "connectwise_manage",
            "fields": {"bogusField": "x"},
        })
        assert resp.status_code == 400

    async def test_custom_template_accepts_any_field(self, client):
        resp = await client.post("/api/admin/secrets", json={
            "name": "custom_thing", "type": "custom",
            "fields": {"anyKey": "anyVal", "another": "val2"},
        })
        assert resp.status_code == 200
        resp2 = await client.get("/api/admin/secrets")
        entry = next(s for s in resp2.json()["secrets"] if s["name"] == "CUSTOM_THING")
        names = {f["name"] for f in entry["fields"]}
        assert names == {"anyKey", "another"}

    async def test_legacy_string_still_works(self, client):
        """Legacy {name, value} payload still creates a string secret."""
        resp = await client.post("/api/admin/secrets", json={"name": "legacy", "value": "abc123"})
        assert resp.status_code == 200
        assert resp.json()["kind"] == "string"
        resp2 = await client.get("/api/admin/secrets")
        entry = next(s for s in resp2.json()["secrets"] if s["name"] == "LEGACY")
        assert entry["kind"] == "string"


class TestSecretScope:
    """Per-secret instance scope (who is this secret allowed to mirror to)."""

    async def test_scope_defaults_empty(self, client):
        await client.post("/api/admin/secrets", json={"name": "k", "value": "v"})
        resp = await client.get("/api/admin/secrets/K/scope")
        assert resp.status_code == 200
        assert resp.json()["allowed_instances"] == []

    async def test_set_and_read_scope(self, client):
        await client.post("/api/admin/secrets", json={"name": "k", "value": "v"})
        resp = await client.put(
            "/api/admin/secrets/K/scope",
            json={"allowed_instances": ["inst_a", "inst_b"]},
        )
        assert resp.status_code == 200
        assert resp.json()["allowed_instances"] == ["inst_a", "inst_b"]
        resp2 = await client.get("/api/admin/secrets/K/scope")
        assert resp2.json()["allowed_instances"] == ["inst_a", "inst_b"]

    async def test_empty_scope_means_all_instances(self, client):
        """Setting allowed_instances=[] clears the restriction."""
        await client.post("/api/admin/secrets", json={"name": "k", "value": "v"})
        await client.put("/api/admin/secrets/K/scope", json={"allowed_instances": ["inst_a"]})
        resp = await client.put("/api/admin/secrets/K/scope", json={"allowed_instances": []})
        assert resp.json()["allowed_instances"] == []

    async def test_scope_deduped(self, client):
        await client.post("/api/admin/secrets", json={"name": "k", "value": "v"})
        resp = await client.put(
            "/api/admin/secrets/K/scope",
            json={"allowed_instances": ["inst_a", "inst_b", "inst_a"]},
        )
        assert resp.json()["allowed_instances"] == ["inst_a", "inst_b"]

    async def test_scope_cleared_on_delete(self, client, test_db):
        await client.post("/api/admin/secrets", json={"name": "k", "value": "v"})
        await client.put("/api/admin/secrets/K/scope", json={"allowed_instances": ["inst_a"]})
        # Sanity: the scope row exists.
        assert [r["key"] for r in await test_db.fetch("SELECT key FROM secret_scopes")] == ["K"]
        # Delete the secret — scope entry should be cleared.
        await client.delete("/api/admin/secrets/K")
        assert await test_db.fetch("SELECT key FROM secret_scopes") == []
        assert await test_db.fetch("SELECT key FROM secret_store") == []

    async def test_scope_appears_in_secrets_list(self, client):
        await client.post("/api/admin/secrets", json={"name": "k", "value": "v"})
        await client.put("/api/admin/secrets/K/scope", json={"allowed_instances": ["inst_a"]})
        resp = await client.get("/api/admin/secrets")
        entry = next(s for s in resp.json()["secrets"] if s["name"] == "K")
        assert entry["allowed_instances"] == ["inst_a"]

    async def test_scope_unknown_secret(self, client):
        resp = await client.get("/api/admin/secrets/NOPE/scope")
        assert resp.status_code == 404
        resp2 = await client.put(
            "/api/admin/secrets/NOPE/scope", json={"allowed_instances": []},
        )
        assert resp2.status_code == 404

    def test_is_secret_allowed_on_instance(self, tmp_data_dir):
        """Helper used by the mirror guard."""
        from backend.config import (
            encrypt_value,
            is_secret_allowed_on_instance,
            save_secret_scopes,
            save_secrets,
        )
        save_secrets({"K": encrypt_value("v")})
        # Unscoped: allowed on anything.
        assert is_secret_allowed_on_instance("K", "inst_any")
        # Scoped: only allowed on listed instances.
        save_secret_scopes({"K": ["inst_a"]})
        assert is_secret_allowed_on_instance("K", "inst_a")
        assert not is_secret_allowed_on_instance("K", "inst_b")


class TestEnvVars:
    """Test /api/admin/env endpoint."""

    async def test_list_env_vars(self, client):
        with patch.dict(os.environ, {"N8N_TEST_VAR": "hello", "UNRELATED": "skip"}):
            resp = await client.get("/api/admin/env")
            assert resp.status_code == 200
            names = [v["name"] for v in resp.json()["variables"]]
            assert "N8N_TEST_VAR" in names
            assert "UNRELATED" not in names


class TestConfigReset:
    """Test POST /api/admin/reset."""

    async def test_reset_config(self, client, tmp_data_dir):
        from backend.config import save_config
        save_config({"theme": "cyberpunk", "instances": [{"id": "x"}]})

        resp = await client.post("/api/admin/reset")
        assert resp.status_code == 200
        assert resp.json()["success"] is True

        from backend.config import load_config
        assert load_config() == {}
