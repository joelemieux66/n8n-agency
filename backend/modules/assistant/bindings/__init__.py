"""D1 — Agent resource bindings.

Spec: docs/specs/d1-agent-resource-bindings.md (status: ready)

Re-exports the public surface used by the agent runner, the agents router,
and (eventually) the M2 flow runtime.

Status: STUB. No wiring yet. agd-builder picks up from the spec.
"""

from backend.modules.assistant.bindings.grant import mint_grant  # noqa: F401
from backend.modules.assistant.bindings.merge import merge_bindings  # noqa: F401
from backend.modules.assistant.bindings.resolver import resolve_bindings  # noqa: F401
from backend.modules.assistant.bindings.schema import (  # noqa: F401
    AgentBindings,
    ContainerBinding,
    DatabaseBinding,
    KnowledgeBinding,
    MCPBinding,
    SecretBinding,
)
