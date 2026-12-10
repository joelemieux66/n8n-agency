"""Platform adapter abstract base class.

Every concrete platform (n8n, Airflow, Prefect, Flowise, generic REST, ...) is
an implementation of `PlatformAdapter` living under `backend/adapters/platforms/`.
Phase 0 defines the contract only; concrete adapters land in Phase 1.

Design goals:

* **Driver-agnostic call site.** The rest of the app only knows this interface.
  Swapping platforms is a new adapter file, not a refactor of every module.
* **Error taxonomy.** Adapters raise one of six specific exception types so
  call sites can handle retry, auth rotation, rate-limit backoff, and dead-
  letter routing uniformly across platforms.
* **Optional methods.** Everything that isn't universally supported (log
  streaming, export/import, activate toggle, cost data) has a default
  implementation that signals "not supported" cleanly so higher-level
  features degrade gracefully per-platform.
* **Config schema is the contract with the frontend.** `get_config_schema()`
  drives the dynamic add-instance form. `validate_config()` is called
  server-side before a POST /api/instances save.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional

# ── Data contracts ──────────────────────────────────────────────────────────


@dataclass
class WorkflowSummary:
    id: str
    name: str
    active: bool
    trigger_type: str
    tags: list[str]
    created_at: str
    updated_at: str
    platform_meta: dict = field(default_factory=dict)


@dataclass
class CostData:
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float


@dataclass
class ExecutionSummary:
    id: str
    workflow_id: str
    workflow_name: str
    status: str
    mode: str
    started_at: str
    finished_at: str
    cost_data: Optional[CostData] = None
    error: Optional[dict] = None
    platform_meta: dict = field(default_factory=dict)


@dataclass
class ConnectionStatus:
    connected: bool
    message: str
    platform_version: str = ""
    platform_meta: dict = field(default_factory=dict)


# ── Error taxonomy ──────────────────────────────────────────────────────────


class AdapterError(Exception):
    """Base class for platform adapter errors. Catch this to handle all
    adapter-level failures uniformly."""


class AdapterAuthError(AdapterError):
    """401/403 from the platform — credentials bad or revoked. Do not retry;
    surface to the user and prompt rotation."""


class AdapterNotFoundError(AdapterError):
    """Workflow / execution / instance does not exist on the platform."""


class AdapterRateLimitError(AdapterError):
    """429 / platform-specific rate-limit signal. Retry after `retry_after` seconds."""

    def __init__(self, message: str, retry_after: int = 60):
        super().__init__(message)
        self.retry_after = retry_after


class AdapterNetworkError(AdapterError):
    """DNS failure, TCP reset, timeout. Transient — retry with backoff."""


class AdapterPlatformError(AdapterError):
    """5xx from the platform. Transient; retry with backoff."""


class AdapterValidationError(AdapterError):
    """400 from the platform — payload is invalid. Do not retry; surface."""


# ── Abstract base ──────────────────────────────────────────────────────────


class PlatformAdapter(ABC):
    """Contract every platform adapter must implement.

    Subclasses set class-level attributes to describe their identity and
    capabilities, then implement the abstract async methods. Optional
    capabilities (streaming, cost data, export/import, activate toggle) have
    default implementations that raise `NotImplementedError` or return `None`
    so higher-level code can feature-detect cleanly.
    """

    #: Stable machine-readable identifier used in the `platform` column of the
    #: instances table and in the frontend platform picker. Lowercase snake.
    PLATFORM_KEY: str = ""

    #: Human-readable label shown in UI. May include spaces / capitalization.
    DISPLAY_NAME: str = ""

    #: True if the adapter supports `stream_logs()` for real-time tailing.
    SUPPORTS_STREAMING: bool = False

    #: True if the platform exposes token/cost data we can map into
    #: `CostData`. Used by Phase 3 cost pipeline to decide whether to call
    #: `get_cost_data()`.
    SUPPORTS_COST_DATA: bool = False

    def __init__(self, instance_id: str, config: dict[str, Any]):
        """
        Args:
            instance_id: The `instances.id` row that created this adapter.
            config:       Decrypted credentials + platform settings. Caller
                          (registry) is responsible for decrypting any
                          Fernet-wrapped fields before construction.
        """
        self.instance_id = instance_id
        self.config = config

    # ── Required capabilities ────────────────────────────────────────────

    @abstractmethod
    async def test_connection(self) -> ConnectionStatus:
        """Verify credentials + reachability. Must not raise for recoverable
        errors — return ConnectionStatus(connected=False, message=...)."""

    @abstractmethod
    async def list_workflows(
        self,
        active_only: bool = False,
        name_contains: str = "",
        limit: int = 50,
        cursor: str = "",
    ) -> dict:
        """Return `{"workflows": list[WorkflowSummary-as-dict], "next_cursor": str}`.
        `next_cursor` is empty string when there are no more pages."""

    @abstractmethod
    async def get_workflow(self, workflow_id: str) -> Optional[WorkflowSummary]:
        """Return the workflow, or None if not found."""

    @abstractmethod
    async def trigger(self, workflow_id: str, payload: Optional[dict] = None) -> dict:
        """Trigger a workflow run. Returns `{"execution_id": str, ...}`."""

    @abstractmethod
    async def get_execution(self, execution_id: str) -> Optional[ExecutionSummary]:
        """Return the execution, or None if not found."""

    @abstractmethod
    async def list_executions(
        self,
        workflow_id: str = "",
        status: str = "",
        limit: int = 20,
        cursor: str = "",
    ) -> dict:
        """Return `{"executions": list[ExecutionSummary-as-dict], "next_cursor": str}`."""

    # ── Optional capabilities ─────────────────────────────────────────────

    async def stream_logs(self, execution_id: str) -> AsyncIterator[str]:  # pragma: no cover - abstract default
        """Yield log lines for a running execution. Default: empty stream.

        Override in adapters where `SUPPORTS_STREAMING = True`.
        """
        return
        # Unreachable; the bare `return` above ends the coroutine. The
        # `yield` is present so the method is recognized as an async
        # generator at the type level.
        yield ""  # type: ignore[unreachable]

    async def get_cost_data(self, execution_id: str) -> Optional[CostData]:
        """Return cost data for a single execution, or None when the platform
        does not expose token-level data. Override in adapters where
        `SUPPORTS_COST_DATA = True`."""
        return None

    async def export_workflow(self, workflow_id: str) -> dict:
        """Return a JSON-serializable workflow definition. Override in
        adapters that support it; raise otherwise."""
        raise NotImplementedError(f"{self.PLATFORM_KEY} does not support export_workflow")

    async def import_workflow(self, definition: dict, name_override: Optional[str] = None) -> dict:
        """Import a workflow definition. Returns the platform's new ID.
        Override in adapters that support it."""
        raise NotImplementedError(f"{self.PLATFORM_KEY} does not support import_workflow")

    async def set_workflow_active(self, workflow_id: str, active: bool) -> dict:
        """Toggle activation. Override where the platform supports it."""
        raise NotImplementedError(f"{self.PLATFORM_KEY} does not support set_workflow_active")

    # ── Lifecycle ────────────────────────────────────────────────────────

    async def health_check(self) -> ConnectionStatus:
        """Cheap liveness probe. Dashboard grid polls this every ~30s.

        Default implementation delegates to `test_connection()`. Override when
        the platform exposes a dedicated `/healthz` endpoint so we don't burn
        the auth / rate-limit budget on a per-instance 30s poll.
        """
        return await self.test_connection()

    async def close(self) -> None:
        """Release httpx clients, WebSocket handles, file descriptors.

        Called on instance delete and on app shutdown. Default: no-op.
        Override in adapters that hold persistent connections.
        """
        return None

    # ── Class-level metadata (frontend contract) ─────────────────────────

    @classmethod
    def get_config_schema(cls) -> dict:
        """JSON-schema-ish shape consumed by the frontend to render the
        add-instance form. Keys are field names, values are
        `{type, label, required, placeholder?, help?}`.

        `type` is one of: `"string"`, `"secret"`, `"number"`, `"boolean"`,
        `"select"` (with `"options": [{"label", "value"}]`).
        """
        return {}

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        """Return a list of validation error messages. Empty list = valid.

        Called by `POST /api/instances` and `PUT /api/instances/{id}` before
        saving. Keep checks synchronous (no network calls). Network checks
        belong in `test_connection()`.
        """
        return []


__all__ = [
    # dataclasses
    "WorkflowSummary",
    "ExecutionSummary",
    "CostData",
    "ConnectionStatus",
    # errors
    "AdapterError",
    "AdapterAuthError",
    "AdapterNotFoundError",
    "AdapterRateLimitError",
    "AdapterNetworkError",
    "AdapterPlatformError",
    "AdapterValidationError",
    # abc
    "PlatformAdapter",
]
