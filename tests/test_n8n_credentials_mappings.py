"""Tests for n8n_credentials.mappings — single-value and compound payload builds."""

import pytest


class TestSingleValueOverride:
    def test_anthropic_override(self):
        from backend.modules.n8n_credentials.mappings import build_credential_payload

        p = build_credential_payload("ANTHROPIC_KEY", "sk-ant-123", "anthropicApi")
        assert p["type"] == "anthropicApi"
        assert p["data"]["apiKey"] == "sk-ant-123"
        assert p["data"]["headerValue"] == "sk-ant-123"
        assert p["data"]["headerName"] == "x-api-key"
        assert "(from n8n Agency: $ANTHROPIC_KEY)" in p["name"]

    def test_openai_override(self):
        from backend.modules.n8n_credentials.mappings import build_credential_payload

        p = build_credential_payload("OPEN_AI_KEY", "sk-p-abc", "openAiApi")
        assert p["data"]["apiKey"] == "sk-p-abc"

    def test_single_value_rejected_for_compound_type(self):
        from backend.modules.n8n_credentials.mappings import build_credential_payload

        with pytest.raises(ValueError, match="requires a compound"):
            build_credential_payload("CW", "some-string", "connectWiseManageApi")


class TestCompoundMapping:
    def test_connectwise_all_fields(self):
        from backend.modules.n8n_credentials.mappings import build_credential_payload

        compound = {
            "siteUrl":    "https://cw.example.com",
            "companyId":  "acme",
            "publicKey":  "pub-abc",
            "privateKey": "priv-xyz",
            "clientId":   "client-123",
        }
        p = build_credential_payload("CW_PROD", compound, "connectWiseManageApi")
        assert p["type"] == "connectWiseManageApi"
        assert p["data"]["siteUrl"] == "https://cw.example.com"
        assert p["data"]["companyId"] == "acme"
        assert p["data"]["publicKey"] == "pub-abc"
        assert p["data"]["privateKey"] == "priv-xyz"
        assert p["data"]["clientId"] == "client-123"
        assert "(from n8n Agency: $CW_PROD)" in p["name"]

    def test_google_oauth2_client(self):
        from backend.modules.n8n_credentials.mappings import build_credential_payload

        p = build_credential_payload(
            "GOOGLE_OAUTH",
            {"clientId": "id-1", "clientSecret": "sec-1"},
            "googleOAuth2Api",
        )
        assert p["data"]["clientId"] == "id-1"
        assert p["data"]["clientSecret"] == "sec-1"

    def test_aws_with_region_override(self):
        from backend.modules.n8n_credentials.mappings import build_credential_payload

        p = build_credential_payload(
            "AWS_PROD",
            {"accessKeyId": "AKIA...", "secretAccessKey": "sss", "region": "eu-west-1"},
            "aws",
        )
        assert p["data"]["region"] == "eu-west-1"

    def test_compound_rejected_for_single_value_type(self):
        from backend.modules.n8n_credentials.mappings import build_credential_payload

        with pytest.raises(ValueError, match="single-value credential"):
            build_credential_payload(
                "CW", {"publicKey": "x"}, "anthropicApi",
            )

    def test_missing_required_compound_field(self):
        from backend.modules.n8n_credentials.mappings import build_credential_payload

        with pytest.raises(ValueError, match="missing required field 'privateKey'"):
            build_credential_payload(
                "CW",
                {"siteUrl": "x", "companyId": "y", "publicKey": "z", "clientId": "w"},
                "connectWiseManageApi",
            )

    def test_unknown_compound_type_without_template(self):
        """Compound secret against a schema-only (no override) type must error cleanly."""
        from backend.modules.n8n_credentials.mappings import build_credential_payload

        # Pass a type not in CRED_TYPES. Feed a minimal schema so we take the
        # schema-derived path, then verify it refuses the dict value.
        schema = {"properties": {"apiKey": {"type": "string"}}, "required": ["apiKey"]}
        with pytest.raises(ValueError, match="no compound template"):
            build_credential_payload(
                "SOMETHING", {"apiKey": "x"}, "notARegisteredType", schema=schema,
            )
