"""Execution Contract — per-run bounded execution spec.

Override pattern for C1 / license tiers: import
`backend.modules.execution_contracts.contracts as _c` and reassign
`_c.DEFAULT_MAX_TOKENS = 50_000` (etc.) during FastAPI lifespan.
The constants are read at construction time, so changes apply to every
contract built after the patch. Do not rewrite `ExecutionContract.__init__`.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator

# Module-level defaults — C1 overrides by monkey-patching these at startup.
DEFAULT_MAX_TOKENS: int = 100_000
DEFAULT_MAX_TOOL_CALLS: int = 50
DEFAULT_MAX_WALL_CLOCK: int = 1800


class ContractError(ValueError):
    """Raised when an ExecutionContract fails construction or validation."""


class ExecutionContract(BaseModel):
    # C1: replace with tenant_default_contract()

    run_id: str
    agent_slug: str
    tenant_id: str  # required, no default — see §6 inheritance rule

    required_outputs: list[str] = []
    output_schema: dict | None = None  # JSON Schema draft-07

    # Empty list = deny all. The runner's default constructor populates with the agent's full eligible set.
    max_tokens: int = Field(default_factory=lambda: DEFAULT_MAX_TOKENS)
    max_tool_calls: int = Field(default_factory=lambda: DEFAULT_MAX_TOOL_CALLS)
    max_wall_clock_seconds: int = Field(default_factory=lambda: DEFAULT_MAX_WALL_CLOCK)

    # Empty list = deny all. The runner's default constructor populates each
    # with the agent's full eligible set.
    allowed_mcps: list[str] = []
    allowed_containers: list[str] = []
    allowed_knowledge_sources: list[str] = []
    allowed_secrets: list[str] = []

    completion_conditions: list[str] = []
    require_evaluator_sign_off: bool = False

    artifact_dir: Path | None = None  # derived if None — see resolved_artifact_dir()

    agent_definition_hash: str  # sha256 hex; stamped by runner pre-spawn; D6 uses for replay drift detection

    @field_validator("run_id")
    @classmethod
    def _run_id_fmt(cls, v: str) -> str:
        if not re.fullmatch(r"[a-f0-9]{32}", v):
            raise ValueError(f"run_id must be 32-char lowercase hex UUID4: {v!r}")
        return v

    @field_validator("agent_slug")
    @classmethod
    def _agent_slug_fmt(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", v):
            raise ValueError(f"agent_slug invalid: {v!r}")
        return v

    @field_validator("required_outputs")
    @classmethod
    def _safe_paths(cls, v: list[str]) -> list[str]:
        for p in v:
            if ".." in p or p.startswith("/") or (len(p) > 1 and p[1] == ":"):
                raise ValueError(f"required_outputs entry is unsafe: {p!r}")
        return v

    @field_validator("output_schema")
    @classmethod
    def _valid_json_schema(cls, v: dict | None) -> dict | None:
        if v is not None:
            try:
                import jsonschema  # type: ignore[import]
                jsonschema.Draft7Validator.check_schema(v)
            except ImportError:
                pass  # jsonschema optional — skip validation if not installed
            except Exception as exc:
                raise ValueError(f"output_schema is not valid JSON Schema draft-07: {exc}") from exc
        return v

    @field_validator("max_tokens")
    @classmethod
    def _max_tokens_range(cls, v: int) -> int:
        if not (1 <= v <= 2_000_000):
            raise ValueError(f"max_tokens must be 1–2,000,000: {v}")
        return v

    @field_validator("max_tool_calls")
    @classmethod
    def _max_tool_calls_range(cls, v: int) -> int:
        # v2: consider per-tool weights when D6 surfaces cost-per-tool data
        if not (1 <= v <= 1000):
            raise ValueError(f"max_tool_calls must be 1–1000: {v}")
        return v

    @field_validator("max_wall_clock_seconds")
    @classmethod
    def _max_wall_clock_range(cls, v: int) -> int:
        if not (5 <= v <= 7200):
            raise ValueError(f"max_wall_clock_seconds must be 5–7200: {v}")
        return v

    @field_validator("completion_conditions")
    @classmethod
    def _completion_conditions_limits(cls, v: list[str]) -> list[str]:
        if len(v) > 20:
            raise ValueError("completion_conditions: max 20 entries")
        for cond in v:
            if len(cond) > 500:
                raise ValueError("completion_conditions entry exceeds 500 chars")
        return v

    @model_validator(mode="after")
    def _cross_field(self) -> "ExecutionContract":
        if self.require_evaluator_sign_off and not self.completion_conditions:
            raise ValueError("require_evaluator_sign_off=True requires at least one completion_condition")
        if self.output_schema is not None and not self.required_outputs:
            raise ValueError("output_schema requires at least one entry in required_outputs")
        return self

    def resolved_artifact_dir(self) -> Path:
        """Return artifact_dir, deriving from run_id if not explicitly set."""
        if self.artifact_dir is not None:
            return self.artifact_dir
        from datetime import datetime, timezone

        # UTC date, the same day the HA summary reads (public_api/summary.py).
        return Path("data/agent-runs") / datetime.now(timezone.utc).date().isoformat() / self.run_id


def compute_agent_hash(agent_dir: Path) -> str:
    """sha256 of <slug>.prompt.md, <slug>.bindings.yaml, <slug>.meta.yaml
    concatenated with \\0 separators in that fixed order (collision defense —
    without a separator, moving content between files yields the same digest).

    Missing files are read as empty bytes — legacy agents pre-D1 that have no
    sidecars still get a consistent, deterministic hash.
    """
    slug = agent_dir.name
    files = [
        agent_dir / f"{slug}.prompt.md",
        agent_dir / f"{slug}.bindings.yaml",
        agent_dir / f"{slug}.meta.yaml",
    ]
    h = hashlib.sha256()
    for i, p in enumerate(files):
        if i > 0:
            h.update(b"\0")
        h.update(p.read_bytes() if p.exists() else b"")
    return h.hexdigest()
