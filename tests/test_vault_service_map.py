import pytest

from backend.modules.vault.service_map import (
    SECRET_TO_SERVICE,
    UnknownSecretError,
    service_for_secret,
)


@pytest.mark.parametrize(
    "secret_name, expected_service",
    [
        ("openai_api_key", "openai"),
        ("anthropic_api_key", "anthropic"),
        ("qdrant_api_key", "qdrant"),
        ("voyage_api_key", "voyage"),
        ("ollama_api_key", "ollama"),
    ],
)
def test_service_for_secret_happy_path(secret_name: str, expected_service: str) -> None:
    assert service_for_secret(secret_name) == expected_service


def test_service_for_secret_unknown_raises() -> None:
    with pytest.raises(UnknownSecretError) as exc_info:
        service_for_secret("nonexistent_key")
    assert exc_info.value.name == "nonexistent_key"
    assert "nonexistent_key" in str(exc_info.value)


def test_unknown_secret_error_is_not_plain_key_error() -> None:
    with pytest.raises(UnknownSecretError):
        service_for_secret("bad_key")


def test_secret_to_service_covers_all_known_providers() -> None:
    expected_keys = {"openai_api_key", "anthropic_api_key", "qdrant_api_key", "voyage_api_key", "ollama_api_key"}
    assert expected_keys <= set(SECRET_TO_SERVICE.keys())
