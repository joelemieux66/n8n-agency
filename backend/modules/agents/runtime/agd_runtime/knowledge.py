"""agd_runtime.knowledge — knowledge source client (stub, C1 fan-out deferred).

Spec: docs/specs/d1-agent-resource-bindings.md §9.3 / §4.3.4

KnowledgeClient.search(query) fans out across the agent's bound knowledge
sources. v1 stub: returns [] with a log line. The real fan-out (Qdrant,
remote search APIs) ships with C1.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


class KnowledgeClient:
    """Async client for knowledge source queries.

    Usage:
        results = await agd.knowledge.search("n8n webhook setup")
    """

    def __init__(self, bindings: list[dict[str, Any]]) -> None:
        self._bindings = bindings

    async def search(self, query: str, *, top_k: int = 5) -> list[dict[str, Any]]:
        """Fan-out search across bound knowledge sources.

        v1: stub implementation — returns [] until C1 fan-out lands.
        """
        if not self._bindings:
            return []

        aliases = [b.get("alias", "?") for b in self._bindings]
        logger.info(
            "KnowledgeClient.search: query=%r top_k=%d sources=%s — stub, returning []",
            query[:80], top_k, aliases,
        )
        # C1 hook: for each binding, fan out to b["kind"] backend
        # (qdrant → Qdrant client, etc.), merge results by score.
        return []
