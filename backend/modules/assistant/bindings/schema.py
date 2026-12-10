"""Pydantic models for D1 bindings.

Spec: docs/specs/d1-agent-resource-bindings.md §3.3

The shape mirrors what an agent's `data/agents/<slug>.bindings.yaml` looks
like. Aliases are unique within a category, not across categories — the
runner namespaces them at injection time (`db.ops_db`, `secret.SLACK_TOKEN`).

Status: STUB schema only. No validators beyond field shape. agd-builder
fills in the duplicate-alias check, the `$NAME` regex on secret refs, and
the container-id / source-id existence checks at API layer.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ALIAS_RE = r"^[a-z][a-z0-9_]{0,31}$"


class DatabaseBinding(BaseModel):
    """A database container the agent is allowed to talk to.

    The runner assembles a DSN at spawn time using `secret_ref` for the
    password. `read_only=True` (default) routes through a read-only role;
    `False` requires explicit operator opt-in via the picker.
    """

    alias: str = Field(pattern=ALIAS_RE)
    container_id: str
    secret_ref: str  # "$NAME" reference, F-spec resolution
    database: str | None = None
    read_only: bool = True


class ContainerBinding(BaseModel):
    """A container the agent can introspect / control via verb allow-list.

    `destroy` is never in the default allow-list. The picker requires an
    explicit confirm to add it.
    """

    alias: str = Field(pattern=ALIAS_RE)
    container_id: str
    allow: list[Literal["inspect", "logs", "restart", "recreate", "destroy"]]


class SecretBinding(BaseModel):
    """A `$NAME` secret the agent can fetch via the Vault grant broker.

    The runner never sees the resolved value. It mints a Vault grant with
    `alias`-keyed entries; the agent calls `agd.secrets.get(alias)` to
    fetch the value over a short-lived capability token.
    """

    alias: str = Field(pattern=ALIAS_RE)
    ref: str  # "$NAME"
    scope: str = ""  # opaque hint forwarded to Vault token-mint


class MCPBinding(BaseModel):
    """An MCP server the agent's MCP client is allowed to use.

    `tools=None` exposes every tool the server advertises. A non-null list
    filters tool discovery to the named subset.

    Subject to E1 visibility scoping at the resolver level — a binding
    against an MCP server invisible to the agent's tenant is rejected at
    Phase 1 of resolution.
    """

    alias: str = Field(pattern=ALIAS_RE)
    slug: str
    tools: list[str] | None = None


class KnowledgeBinding(BaseModel):
    """A knowledge source (Qdrant collection, file folder, etc.) the agent
    is allowed to query.

    The resolver fans queries across the union of bound source_ids + the
    tenant's shared sources (C1 hook; today empty for tenant=default).
    """

    alias: str = Field(pattern=ALIAS_RE)
    source_id: int
    mode: Literal["read", "read_write"] = "read"


class AgentBindings(BaseModel):
    """Top-level bindings dict on an agent definition.

    Categories are explicit so the K4 wizard can walk them stage-by-stage.
    Empty lists are the default for every category; an agent with no
    bindings is `AgentBindings()`.
    """

    databases: list[DatabaseBinding] = []
    containers: list[ContainerBinding] = []
    secrets: list[SecretBinding] = []
    mcps: list[MCPBinding] = []
    knowledge: list[KnowledgeBinding] = []

    # TODO D1 impl: cross-list duplicate-alias-within-category validation
    # TODO D1 impl: assert secret_ref starts with "$" and matches NAME regex
    # TODO D1 impl: at API layer, validate container_id / source_id / mcp slug
    #               actually exist before persisting (422 on miss).
