"""agd_runtime — AgeniusDesk agent runtime shim.

Spec: docs/specs/d1-agent-resource-bindings.md §9.3

This package is injected into the agent subprocess's PYTHONPATH by the
runner. It exposes a module-level `agd` object with typed handles for every
bound resource category.

Usage in agent code:
    from agd_runtime import agd

    # Fetch a secret
    token = await agd.secrets.get("SLACK_TOKEN")

    # Assemble a DB DSN (lazy — fetches password via grant on first call)
    dsn = await agd.databases["ops_db"].dsn()

    # Container operations (allow-list enforced)
    logs = await agd.containers["n8n_prod"].logs(tail=100)

    # Knowledge search (C1 fan-out — stub in v1)
    results = await agd.knowledge.search("n8n webhook setup")

    # MCP tool call
    note = await agd.mcps["legacy_kb"].call("search_notes", query="webhook")

The agd object is built from the environment variables injected by the runner
(AGD_VAULT_GRANT_TOKEN, AGD_VAULT_GRANT_URL, AGD_BINDINGS_JSON).

Backwards compat: if AGD_BINDINGS_JSON is not set (legacy agent without
bindings), the agd object is an empty stub — all category dicts are empty and
no secrets client is available. Legacy agents that don't import agd_runtime
are unaffected.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class _AgdRuntime:
    """Module-level singleton holding all resolved resource handles."""

    secrets: Any  # SecretsClient
    databases: dict[str, Any]  # alias -> DatabaseHandle
    containers: dict[str, Any]  # alias -> ContainerHandle
    knowledge: Any  # KnowledgeClient
    mcps: dict[str, Any]  # alias -> MCPHandle


def _build_runtime() -> "_AgdRuntime":
    """Construct the runtime object from subprocess env."""
    from agd_runtime.containers import ContainerHandle
    from agd_runtime.databases import DatabaseHandle
    from agd_runtime.knowledge import KnowledgeClient
    from agd_runtime.mcps import MCPHandle
    from agd_runtime.secrets import SecretsClient

    secrets_client = SecretsClient()

    raw = os.environ.get("AGD_BINDINGS_JSON", "")
    if not raw:
        logger.debug("agd_runtime: AGD_BINDINGS_JSON not set — empty bindings (legacy mode)")
        return _AgdRuntime(
            secrets=secrets_client,
            databases={},
            containers={},
            knowledge=KnowledgeClient([]),
            mcps={},
        )

    try:
        resolved: dict[str, Any] = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("agd_runtime: AGD_BINDINGS_JSON is malformed: %s — falling back to empty", exc)
        return _AgdRuntime(
            secrets=secrets_client,
            databases={},
            containers={},
            knowledge=KnowledgeClient([]),
            mcps={},
        )

    databases = {
        b["alias"]: DatabaseHandle(b, secrets_client)
        for b in resolved.get("databases", [])
    }
    containers = {
        b["alias"]: ContainerHandle(b)
        for b in resolved.get("containers", [])
    }
    mcps = {
        b["alias"]: MCPHandle(b)
        for b in resolved.get("mcps", [])
    }
    knowledge = KnowledgeClient(resolved.get("knowledge", []))

    return _AgdRuntime(
        secrets=secrets_client,
        databases=databases,
        containers=containers,
        knowledge=knowledge,
        mcps=mcps,
    )


# Module-level singleton — built once at import time.
agd: _AgdRuntime = _build_runtime()

__all__ = ["agd", "_AgdRuntime"]
