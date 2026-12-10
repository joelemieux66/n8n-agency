"""Maps AGD allowed_secrets names to agent-vault service names."""

from __future__ import annotations


class UnknownSecretError(KeyError):
    """Raised when a secret name has no corresponding Vault service."""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"No Vault service mapping for secret '{name}'")


SECRET_TO_SERVICE: dict[str, str] = {
    "openai_api_key": "openai",
    "anthropic_api_key": "anthropic",
    "qdrant_api_key": "qdrant",
    "voyage_api_key": "voyage",  # deprecated, transitional
    "ollama_api_key": "ollama",  # no real auth, but keeps audit log consistent
}


def service_for_secret(name: str) -> str:
    """Return the Vault service name for an AGD secret name.

    Raises UnknownSecretError for names not in SECRET_TO_SERVICE.
    """
    try:
        return SECRET_TO_SERVICE[name]
    except KeyError:
        raise UnknownSecretError(name)
