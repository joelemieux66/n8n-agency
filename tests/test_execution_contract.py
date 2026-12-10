"""Tests for ExecutionContract: round-trip, validators, three failure-mode tiers.

Failure-mode tiers (asymmetric by design — don't fight the asymmetry):
  1. Budget hard-kill — token/wall-clock budgets kill the run (BudgetWallClockExceeded,
     UsageLimitExceeded). Status='failed', error='budget_*'.
  2. Allow-list soft-continue — BindingDenied is a step-level error; the run continues.
     The agent gets a tool error back and can adapt.
  3. Output/eval post-hoc warn — missing required_outputs → approved=False; the run
     status flips to 'failed' only when require_evaluator_sign_off=True, otherwise
     stays 'complete' with eval issues attached.
"""

from __future__ import annotations

import asyncio
import inspect
import uuid
from pathlib import Path
from typing import Any

import pytest

from backend.modules.execution_contracts.contracts import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_MAX_TOOL_CALLS,
    DEFAULT_MAX_WALL_CLOCK,
    ExecutionContract,
    compute_agent_hash,
)
from backend.modules.execution_contracts.enforcement import (
    BudgetWallClockExceeded,
    build_usage_limits,
    wall_clock_guard,
)
from backend.modules.execution_contracts.evaluator import ArtifactBundle, evaluate_completion

# ── Helpers ──────────────────────────────────────────────────────────────────

def _contract(**overrides: Any) -> ExecutionContract:
    """Build a minimal valid ExecutionContract."""
    defaults: dict[str, Any] = {
        "run_id": uuid.uuid4().hex,
        "agent_slug": "test_agent",
        "tenant_id": "default",
        "agent_definition_hash": "a" * 64,
    }
    defaults.update(overrides)
    return ExecutionContract(**defaults)


# ── Round-trip ───────────────────────────────────────────────────────────────

def test_round_trip_model_dump_validate() -> None:
    c = _contract()
    c2 = ExecutionContract.model_validate(c.model_dump())
    assert c == c2


def test_round_trip_json() -> None:
    c = _contract(required_outputs=["output.json"], max_tokens=50_000)
    c2 = ExecutionContract.model_validate_json(c.model_dump_json())
    assert c2.required_outputs == ["output.json"]
    assert c2.max_tokens == 50_000


def test_artifact_dir_round_trips_as_path() -> None:
    c = _contract(artifact_dir=Path("data/agent-runs/2026-04-26/abc123"))
    d = c.model_dump()
    c2 = ExecutionContract.model_validate(d)
    assert c2.artifact_dir == Path("data/agent-runs/2026-04-26/abc123")


def test_default_constants_applied() -> None:
    c = _contract()
    assert c.max_tokens == DEFAULT_MAX_TOKENS
    assert c.max_tool_calls == DEFAULT_MAX_TOOL_CALLS
    assert c.max_wall_clock_seconds == DEFAULT_MAX_WALL_CLOCK


def test_resolved_artifact_dir_derived_from_run_id() -> None:
    run_id = uuid.uuid4().hex
    c = _contract(run_id=run_id)
    d = c.resolved_artifact_dir()
    assert run_id in str(d)
    assert "agent-runs" in str(d)


def test_resolved_artifact_dir_explicit_overrides() -> None:
    p = Path("custom/path")
    c = _contract(artifact_dir=p)
    assert c.resolved_artifact_dir() == p


# ── Field validators ─────────────────────────────────────────────────────────

def test_run_id_must_be_32_hex() -> None:
    with pytest.raises(Exception):
        _contract(run_id="not-hex-and-too-short")


def test_run_id_uppercase_rejected() -> None:
    with pytest.raises(Exception):
        _contract(run_id="A" * 32)


def test_run_id_dashes_rejected() -> None:
    run_id_with_dashes = str(uuid.uuid4())  # has dashes
    with pytest.raises(Exception):
        _contract(run_id=run_id_with_dashes)


def test_agent_slug_invalid_chars() -> None:
    with pytest.raises(Exception):
        _contract(agent_slug="has spaces")


def test_agent_slug_starts_with_digit() -> None:
    with pytest.raises(Exception):
        _contract(agent_slug="1agent")


def test_agent_slug_uppercase_rejected() -> None:
    with pytest.raises(Exception):
        _contract(agent_slug="MyAgent")


def test_max_tokens_zero_rejected() -> None:
    with pytest.raises(Exception):
        _contract(max_tokens=0)


def test_max_tokens_above_cap_rejected() -> None:
    with pytest.raises(Exception):
        _contract(max_tokens=3_000_000)


def test_max_tool_calls_zero_rejected() -> None:
    with pytest.raises(Exception):
        _contract(max_tool_calls=0)


def test_max_tool_calls_above_cap_rejected() -> None:
    with pytest.raises(Exception):
        _contract(max_tool_calls=1001)


def test_max_wall_clock_below_min_rejected() -> None:
    with pytest.raises(Exception):
        _contract(max_wall_clock_seconds=4)


def test_max_wall_clock_above_cap_rejected() -> None:
    with pytest.raises(Exception):
        _contract(max_wall_clock_seconds=7201)


def test_required_outputs_dotdot_rejected() -> None:
    with pytest.raises(Exception):
        _contract(required_outputs=["../../../etc/passwd"])


def test_required_outputs_absolute_path_rejected() -> None:
    with pytest.raises(Exception):
        _contract(required_outputs=["/etc/passwd"])


def test_required_outputs_windows_drive_rejected() -> None:
    with pytest.raises(Exception):
        _contract(required_outputs=["C:/secrets.txt"])


def test_completion_conditions_over_20_rejected() -> None:
    with pytest.raises(Exception):
        _contract(completion_conditions=["cond"] * 21)


def test_completion_condition_over_500_chars_rejected() -> None:
    with pytest.raises(Exception):
        _contract(completion_conditions=["x" * 501])


def test_require_sign_off_without_conditions_rejected() -> None:
    with pytest.raises(Exception):
        _contract(require_evaluator_sign_off=True, completion_conditions=[])


def test_output_schema_without_required_outputs_rejected() -> None:
    with pytest.raises(Exception):
        _contract(output_schema={"type": "object"}, required_outputs=[])


def test_valid_contract_with_all_optional_fields() -> None:
    c = _contract(
        required_outputs=["output.json"],
        output_schema={"type": "object"},
        max_tokens=1000,
        max_tool_calls=5,
        max_wall_clock_seconds=60,
        allowed_mcps=["my_mcp"],
        allowed_containers=["web"],
        allowed_knowledge_sources=["kb1"],
        allowed_secrets=["openai_api_key"],
        completion_conditions=["Output must contain a summary"],
        require_evaluator_sign_off=True,
    )
    assert c.max_tokens == 1000


# ── compute_agent_hash ───────────────────────────────────────────────────────

def test_compute_agent_hash_deterministic(tmp_path: Path) -> None:
    slug = "my_agent"
    d = tmp_path / slug
    d.mkdir()
    (d / f"{slug}.prompt.md").write_text("Hello")
    (d / f"{slug}.bindings.yaml").write_text("secrets: []")
    (d / f"{slug}.meta.yaml").write_text("name: my_agent")

    assert compute_agent_hash(d) == compute_agent_hash(d)
    assert len(compute_agent_hash(d)) == 64  # sha256 hex


def test_compute_agent_hash_changes_on_edit(tmp_path: Path) -> None:
    slug = "my_agent"
    d = tmp_path / slug
    d.mkdir()
    (d / f"{slug}.prompt.md").write_text("v1")
    (d / f"{slug}.bindings.yaml").write_bytes(b"")
    (d / f"{slug}.meta.yaml").write_bytes(b"")

    h1 = compute_agent_hash(d)
    (d / f"{slug}.prompt.md").write_text("v2")
    assert compute_agent_hash(d) != h1


def test_compute_agent_hash_missing_files_empty_bytes(tmp_path: Path) -> None:
    slug = "legacy_agent"
    d = tmp_path / slug
    d.mkdir()
    # No sidecar files — all read as empty bytes
    h = compute_agent_hash(d)
    assert len(h) == 64


def test_compute_agent_hash_null_separator_prevents_collision(tmp_path: Path) -> None:
    """Moving content between files must change the hash (\\0 separator)."""
    slug = "agent_a"
    d = tmp_path / slug
    d.mkdir()
    (d / f"{slug}.prompt.md").write_bytes(b"AB")
    (d / f"{slug}.bindings.yaml").write_bytes(b"CD")
    (d / f"{slug}.meta.yaml").write_bytes(b"")
    h1 = compute_agent_hash(d)

    (d / f"{slug}.prompt.md").write_bytes(b"A")
    (d / f"{slug}.bindings.yaml").write_bytes(b"BCD")
    assert compute_agent_hash(d) != h1


def test_compute_agent_hash_fixture_files() -> None:
    """Fixture agent directory in tests/fixtures must produce a stable hash."""
    fixtures_dir = Path(__file__).parent / "fixtures" / "agents" / "sample_agent"
    if not fixtures_dir.exists():
        pytest.skip("fixture agent directory not found")

    h = compute_agent_hash(fixtures_dir)
    assert len(h) == 64
    # Hash is stable (same files)
    assert compute_agent_hash(fixtures_dir) == h


# ── Tier 1: Budget hard-kill ─────────────────────────────────────────────────

async def test_wall_clock_guard_raises_budget_exceeded(monkeypatch: pytest.MonkeyPatch) -> None:
    """wall_clock_guard must translate TimeoutError → BudgetWallClockExceeded."""
    contract = _contract(max_wall_clock_seconds=5)

    import backend.modules.execution_contracts.enforcement as enf

    async def _fake_wait_for(coro: Any, timeout: Any) -> Any:
        try:
            coro.close()
        except Exception:
            pass
        raise asyncio.TimeoutError()

    monkeypatch.setattr(enf.asyncio, "wait_for", _fake_wait_for)

    async def dummy() -> None:
        pass

    with pytest.raises(BudgetWallClockExceeded) as exc_info:
        await wall_clock_guard(contract, dummy())

    assert exc_info.value.seconds == 5


async def test_wall_clock_guard_passes_result_through() -> None:
    contract = _contract(max_wall_clock_seconds=30)

    async def fast() -> str:
        return "done"

    assert await wall_clock_guard(contract, fast()) == "done"


def test_build_usage_limits_values() -> None:
    try:
        from pydantic_ai.usage import UsageLimits  # noqa: F401
    except ImportError:
        pytest.skip("pydantic_ai not installed")

    contract = _contract(max_tokens=50_000, max_tool_calls=20)
    limits = build_usage_limits(contract)
    assert limits.total_tokens_limit == 50_000
    assert limits.request_limit == 20


# ── Tier 2: Allow-list soft-continue ────────────────────────────────────────

def test_binding_denied_is_plain_exception() -> None:
    """BindingDenied must be a catchable Exception, not SystemExit or KeyboardInterrupt.

    The runner catches it at step level and continues — it must not propagate
    as a hard kill or tear down the event loop.
    """
    from backend.modules.assistant.bindings.resolver import BindingDenied

    exc = BindingDenied("container restart denied — not in allow-list")
    assert isinstance(exc, Exception)
    assert not isinstance(exc, SystemExit)
    assert not isinstance(exc, KeyboardInterrupt)


def test_resolver_contract_kwarg_present_and_defaults_none() -> None:
    """resolve_bindings() must accept contract=None without TypeError."""
    from backend.modules.assistant.bindings.resolver import resolve_bindings

    sig = inspect.signature(resolve_bindings)
    assert "contract" in sig.parameters
    assert sig.parameters["contract"].default is None


def test_narrow_bindings_drops_disallowed_aliases() -> None:
    """_narrow_bindings filters entries not in the contract's allowed_* lists."""
    from backend.modules.assistant.bindings.resolver import _narrow_bindings

    resolved = {
        "mcps": [{"alias": "kb_mcp"}, {"alias": "slack_mcp"}],
        "containers": [{"alias": "db"}, {"alias": "web"}],
        "knowledge": [{"alias": "internal_kb"}],
    }
    contract = _contract(
        allowed_mcps=["kb_mcp"],          # slack_mcp should be dropped
        allowed_containers=["web"],        # db should be dropped
        allowed_knowledge_sources=[],      # all dropped
    )
    narrowed = _narrow_bindings(resolved, contract)

    assert narrowed["mcps"] == [{"alias": "kb_mcp"}]
    assert narrowed["containers"] == [{"alias": "web"}]
    assert narrowed["knowledge"] == []
    dropped = narrowed.get("_contract_filtered_aliases", [])
    assert "mcps.slack_mcp" in dropped
    assert "containers.db" in dropped


def test_narrow_bindings_records_dropped_for_d6() -> None:
    """Dropped aliases must appear in _contract_filtered_aliases for D6 observability."""
    from backend.modules.assistant.bindings.resolver import _narrow_bindings

    resolved = {"mcps": [{"alias": "tool_a"}, {"alias": "tool_b"}]}
    contract = _contract(allowed_mcps=["tool_a"])
    narrowed = _narrow_bindings(resolved, contract)

    dropped = narrowed.get("_contract_filtered_aliases", [])
    assert "mcps.tool_b" in dropped


# ── Tier 3: Output/eval post-hoc warn ───────────────────────────────────────

def test_evaluate_completion_missing_required_output(tmp_path: Path) -> None:
    contract = _contract(required_outputs=["output.json"])
    artifacts = ArtifactBundle(tmp_path / "arts")
    artifacts.path.mkdir()
    # output.json intentionally absent

    result = evaluate_completion(contract, {}, artifacts)
    assert result["approved"] is False
    assert any("output.json" in i["condition"] for i in result["issues"] if i["status"] == "fail")


def test_evaluate_completion_all_required_outputs_present(tmp_path: Path) -> None:
    contract = _contract(required_outputs=["summary.md"])
    artifacts = ArtifactBundle(tmp_path / "arts")
    artifacts.path.mkdir()
    (artifacts.path / "summary.md").write_text("Done")

    result = evaluate_completion(contract, {}, artifacts)
    assert result["approved"] is True


def test_evaluate_completion_empty_dir_fails(tmp_path: Path) -> None:
    contract = _contract()
    artifacts = ArtifactBundle(tmp_path / "missing")  # directory doesn't exist

    result = evaluate_completion(contract, {}, artifacts)
    assert result["approved"] is False
    assert any(i["condition"] == "artifact_dir_non_empty" for i in result["issues"])


def test_evaluate_completion_never_raises(tmp_path: Path) -> None:
    """evaluate_completion must always return EvalResult, never raise.

    The caller (pydantic_runner) decides whether approved=False means
    status='failed' or just a post-hoc warning — the evaluator doesn't decide.
    """
    contract = _contract(required_outputs=["missing.json", "also_missing.txt"])
    artifacts = ArtifactBundle(tmp_path / "arts")
    artifacts.path.mkdir()

    result = evaluate_completion(contract, {}, artifacts)
    assert isinstance(result, dict)
    assert "approved" in result
    assert "issues" in result
    assert "score" in result


def test_evaluate_completion_completion_conditions_stubbed(tmp_path: Path) -> None:
    """Per-condition evaluation stubs return 'skip' until evaluator agent ships."""
    contract = _contract(
        completion_conditions=["Output must contain a valid JSON report"],
        require_evaluator_sign_off=True,
    )
    artifacts = ArtifactBundle(tmp_path / "arts")
    artifacts.path.mkdir()
    (artifacts.path / "placeholder.txt").write_text("x")

    result = evaluate_completion(contract, {}, artifacts)
    skipped = [i for i in result["issues"] if i["status"] == "skip"]
    assert len(skipped) >= 1
    assert any("evaluator agent" in i["evidence"].lower() for i in skipped)


def test_evaluate_completion_score_zero_when_all_fail(tmp_path: Path) -> None:
    contract = _contract(required_outputs=["a.txt", "b.txt"])
    artifacts = ArtifactBundle(tmp_path / "arts")
    artifacts.path.mkdir()

    result = evaluate_completion(contract, {}, artifacts)
    assert result["score"] == 0.0


def test_evaluate_completion_score_one_when_all_pass(tmp_path: Path) -> None:
    contract = _contract(required_outputs=["report.md"])
    artifacts = ArtifactBundle(tmp_path / "arts")
    artifacts.path.mkdir()
    (artifacts.path / "report.md").write_text("Report content")

    result = evaluate_completion(contract, {}, artifacts)
    assert result["score"] == 1.0
    assert result["approved"] is True
