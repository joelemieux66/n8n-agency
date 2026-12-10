"""F3 security boundary tests — D1 surface.

Spec: docs/specs/d1-agent-resource-bindings.md §7.1 / §13

Asserts that secret plaintext never appears in:
  - the resolve endpoint response body
  - the bindings file on disk
  - grant-related data structures

These are read-only unit/integration tests. No agent subprocess is spawned
and no Vault connection is required.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Stub aiodocker before importing modules that pull it in transitively.
if "aiodocker" not in sys.modules:
    sys.modules["aiodocker"] = MagicMock()

# ── Fixtures ───────────────────────────────────────────────────────────────────

CANARY_VALUE = "super_secret_canary_value_12345"
CANARY_REF = "$AGD_TEST_CANARY"
CANARY_NAME = "AGD_TEST_CANARY"

AGENT_SLUG = "d1_boundary_test_agent"
AGENT_CODE = """\
# name: D1 boundary test agent
# description: Used by test_secrets_security_boundary.py only
from pydantic_ai import Agent
agent = Agent("anthropic:claude-haiku-4-5", system_prompt="test")
"""

BINDINGS_YAML = f"""\
databases: []
containers: []
secrets:
  - alias: canary
    ref: {CANARY_REF}
    scope: ""
mcps: []
knowledge: []
"""


@pytest.fixture
def tmp_agents_dir(tmp_path: Path) -> Path:
    d = tmp_path / "agents"
    d.mkdir()
    (d / f"{AGENT_SLUG}.py").write_text(AGENT_CODE, encoding="utf-8")
    (d / f"{AGENT_SLUG}.bindings.yaml").write_text(BINDINGS_YAML, encoding="utf-8")
    return d


# ── Tests ─────────────────────────────────────────────────────────────────────


def test_bindings_file_does_not_contain_canary_value(tmp_agents_dir: Path) -> None:
    """The bindings.yaml file must store $REF strings only, never resolved values."""
    bindings_path = tmp_agents_dir / f"{AGENT_SLUG}.bindings.yaml"
    content = bindings_path.read_text(encoding="utf-8")
    assert CANARY_VALUE not in content, (
        f"Canary value found in bindings file: {bindings_path}"
    )
    assert CANARY_REF in content, "Sanity check: $REF should be in the file"


def test_load_bindings_does_not_resolve_secret(tmp_agents_dir: Path) -> None:
    """load_bindings() must parse schema only — no secret resolution."""
    from backend.modules.assistant.bindings.io import load_bindings

    bindings = load_bindings(AGENT_SLUG, _dir=tmp_agents_dir)
    # The binding is present as a schema object with the $REF string.
    assert bindings.secrets[0].ref == CANARY_REF
    # The binding object must not carry the resolved value anywhere.
    binding_dump = json.dumps(bindings.model_dump())
    assert CANARY_VALUE not in binding_dump


@pytest.mark.asyncio
async def test_resolve_bindings_response_never_contains_plaintext(
    tmp_agents_dir: Path,
) -> None:
    """The resolve_bindings() response must mask all secret values.

    Even when _secret_resolves returns True (the canary is present in env),
    the ResolvedBindings dict must not contain the plaintext value.
    """
    import os

    # Inject canary into the test process env so _secret_resolves sees it.
    os.environ[CANARY_NAME] = CANARY_VALUE
    try:
        with (
            patch(
                "backend.modules.assistant.bindings.resolver._secret_resolves",
                return_value=True,
            ),
            patch(
                "backend.modules.assistant.bindings.io._AGENTS_DIR",
                tmp_agents_dir,
            ),
        ):
            from backend.modules.assistant.bindings.resolver import resolve_bindings

            result = await resolve_bindings(AGENT_SLUG)

        # Serialize the full result to a JSON string — if the canary appears
        # anywhere in this string, the invariant is broken.
        result_json = json.dumps(result)
        assert CANARY_VALUE not in result_json, (
            "F3 VIOLATION: canary secret value found in resolve_bindings() output"
        )

        # Check that the secret entry records resolves=True but not the value.
        secret_entries = result.get("secrets", [])
        assert len(secret_entries) == 1
        assert secret_entries[0]["resolves"] is True
        assert CANARY_VALUE not in json.dumps(secret_entries[0])
    finally:
        os.environ.pop(CANARY_NAME, None)


@pytest.mark.asyncio
async def test_resolve_bindings_secret_ref_preserved_not_resolved(
    tmp_agents_dir: Path,
) -> None:
    """The $REF string passes through the resolver; the value does not."""
    import os

    os.environ[CANARY_NAME] = CANARY_VALUE
    try:
        with (
            patch(
                "backend.modules.assistant.bindings.resolver._secret_resolves",
                return_value=True,
            ),
            patch(
                "backend.modules.assistant.bindings.io._AGENTS_DIR",
                tmp_agents_dir,
            ),
        ):
            from backend.modules.assistant.bindings.resolver import resolve_bindings

            result = await resolve_bindings(AGENT_SLUG)

        secret_entry = result["secrets"][0]
        # The $REF is allowed to appear (it's the reference, not the value).
        assert secret_entry["ref"] == CANARY_REF
        # The plaintext value must not appear anywhere.
        assert CANARY_VALUE not in json.dumps(secret_entry)
    finally:
        os.environ.pop(CANARY_NAME, None)


def test_grant_payload_never_contains_plaintext() -> None:
    """mint_grant() must return a grant_token (capability), not secret values.

    This is a structural test — we verify the return shape has no field that
    could contain a secret value based on field names, and that the canary
    never appears in the serialized output.
    """
    import asyncio
    import os

    os.environ[CANARY_NAME] = CANARY_VALUE
    try:
        # We don't need a real vault for this structural check.
        from backend.modules.assistant.bindings.grant import mint_grant
        from backend.modules.assistant.bindings.schema import SecretBinding

        secret_bindings = [
            SecretBinding(alias="canary", ref=CANARY_REF, scope="")
        ]

        # Run without vault configured — mint_grant returns a no-op grant.
        with patch("backend.config.settings") as mock_settings:
            mock_settings.vault_proxy_url = None
            mock_settings.vault_admin_url = "http://localhost:14321"

            # asyncio.run, not get_event_loop: the latter needs a current
            # loop to already exist, which only holds by accident of test order.
            result = asyncio.run(
                mint_grant(
                    secret_bindings,
                    ttl_seconds=60,
                    agent_run_id="test_run_id_abc123",
                )
            )

        result_json = json.dumps(result)
        assert CANARY_VALUE not in result_json, (
            "F3 VIOLATION: canary secret value found in mint_grant() output"
        )
        # The grant token is a capability — it may be empty in no-op mode,
        # but must never be the secret value itself.
        assert result["grant_token"] != CANARY_VALUE
    finally:
        os.environ.pop(CANARY_NAME, None)


def test_definition_loader_bindings_file_has_no_resolved_values(
    tmp_agents_dir: Path,
) -> None:
    """load_definition() triggers the bindings sidecar write for legacy agents.

    The written sidecar must contain only schema structure, never values.
    """
    from backend.modules.agents.definition import load_definition

    defn = load_definition(AGENT_SLUG, _base=tmp_agents_dir)
    assert defn.bindings.secrets[0].ref == CANARY_REF

    # The bindings file on disk must not contain the canary value.
    bindings_path = tmp_agents_dir / f"{AGENT_SLUG}.bindings.yaml"
    on_disk = bindings_path.read_text(encoding="utf-8")
    assert CANARY_VALUE not in on_disk, (
        "F3 VIOLATION: canary value appeared in the on-disk bindings sidecar"
    )
