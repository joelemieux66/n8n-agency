"""Integration provider abstract base class.

Observability (LangSmith, LangFuse, Helicone), ticketing (Linear, Jira),
and notification (Slack, Discord) integrations don't fit `PlatformAdapter`
because they don't expose a `trigger(workflow_id, payload)` surface — they
enrich existing cost/error rows and optionally ingest trace data.

Phase 0 defines the contract; concrete providers arrive in Phase 4.

Design parity with PlatformAdapter where possible:
* `get_config_schema()` drives the frontend form
* `validate_config()` is called server-side before save
* `test_connection()` returns a `ConnectionStatus`

Divergence from PlatformAdapter:
* All methods except `test_connection`/`get_config_schema`/`validate_config`
  are optional with no-op defaults — providers vary widely in what they
  expose.
* `kind` differentiates observability/ticketing/notification so the UI
  can group providers.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from backend.adapters.base import ConnectionStatus  # re-use the shared dataclass


class IntegrationProvider(ABC):
    """Contract every integration provider must implement."""

    #: Stable machine-readable identifier, stored in the `provider` column of
    #: the `integrations` table.
    PROVIDER_KEY: str = ""

    #: Human-readable label shown in UI.
    DISPLAY_NAME: str = ""

    #: One of "observability" | "ticketing" | "notification". Stored in the
    #: `kind` column so the UI can group providers cleanly.
    KIND: str = "observability"

    def __init__(self, integration_id: str, config: dict[str, Any]):
        """
        Args:
            integration_id: `integrations.id` row that created this provider.
            config:         Decrypted credentials + settings (caller decrypts
                            any Fernet-wrapped fields before construction).
        """
        self.integration_id = integration_id
        self.config = config

    # ── Required ────────────────────────────────────────────────────────

    @abstractmethod
    async def test_connection(self) -> ConnectionStatus:
        """Verify credentials + reachability. Must not raise on recoverable
        errors — return `ConnectionStatus(connected=False, message=...)`."""

    # ── Optional enrichment hooks (default: identity / no-op) ───────────

    async def enrich_cost_row(self, row: dict) -> dict:
        """Given an `execution_costs` row, return an augmented dict with
        provider-specific fields (trace URL, span count, eval score, etc.).

        Default: returns the row unchanged. Override to add fields.
        """
        return row

    async def enrich_error_row(self, row: dict) -> dict:
        """Given an `errors` row, return an augmented dict with provider-
        specific context (trace link, preceding spans, ...).

        Default: returns the row unchanged.
        """
        return row

    async def ingest_costs(self, since: str) -> int:
        """Pull cost data from the provider and insert into `execution_costs`.
        `since` is an ISO-8601 timestamp; return the number of rows
        inserted/updated. Phase-5 scheduler wires this in.

        Default: no-op, returns 0.
        """
        return 0

    # ── Lifecycle ────────────────────────────────────────────────────────

    async def close(self) -> None:
        """Release httpx clients / handles. Default: no-op."""
        return None

    # ── Class-level metadata (frontend contract) ─────────────────────────

    @classmethod
    def get_config_schema(cls) -> dict:
        """JSON-schema-ish shape consumed by the frontend add-integration
        form. Same field-type vocabulary as `PlatformAdapter.get_config_schema`."""
        return {}

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        """Return list of validation error messages. Empty = valid."""
        return []


__all__ = ["IntegrationProvider", "ConnectionStatus"]
