"""Tests for ArtifactBundle — S2.5 file-backed run artifacts.

Coverage:
  - Round-trip on each public method
  - Atomicity: write_progress under concurrent writers leaves valid JSON
  - Permissions: directory created with mode 0o700 (POSIX only)
  - State machine: legal transitions pass, illegal transitions raise
"""

from __future__ import annotations

import asyncio
import json
import platform
import uuid
from pathlib import Path

import pytest

from backend.modules.execution_contracts.artifacts import _LEGAL_TRANSITIONS, _VALID_PHASES, ArtifactBundle

# ── Helpers ───────────────────────────────────────────────────────────────────

def _bundle(tmp_path: Path, *, suffix: str = "") -> ArtifactBundle:
    return ArtifactBundle(tmp_path / f"run{suffix}")


def _created_bundle(tmp_path: Path, *, suffix: str = "") -> ArtifactBundle:
    bundle = _bundle(tmp_path, suffix=suffix)
    bundle.create(
        run_id=uuid.uuid4().hex,
        agent_slug="test_agent",
        agent_definition_hash="a" * 64,
    )
    return bundle


# ── create() ─────────────────────────────────────────────────────────────────

def test_create_makes_directory(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    bundle.create(run_id="a" * 32, agent_slug="my_agent", agent_definition_hash="b" * 64)
    assert bundle.path.is_dir()


def test_create_writes_plan_md(tmp_path: Path) -> None:
    run_id = "c" * 32
    bundle = _bundle(tmp_path)
    bundle.create(run_id=run_id, agent_slug="my_agent", agent_definition_hash="d" * 64)
    plan = (bundle.path / "plan.md").read_text(encoding="utf-8")
    assert run_id in plan
    assert "my_agent" in plan


def test_create_writes_valid_progress_json(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    progress = bundle.read_progress()
    assert progress["phase"] == "init"
    assert "run_id" in progress
    assert "agent_slug" in progress
    assert progress["current_step"] == 0
    assert progress["tokens_used"] == 0
    assert progress["ended_at"] is None


def test_create_is_idempotent(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    run_id = uuid.uuid4().hex
    bundle.create(run_id=run_id, agent_slug="agent_a", agent_definition_hash="e" * 64)
    original_plan = (bundle.path / "plan.md").read_text()
    # Second call must not overwrite existing files
    bundle.create(run_id=run_id, agent_slug="agent_b", agent_definition_hash="f" * 64)
    assert (bundle.path / "plan.md").read_text() == original_plan


@pytest.mark.skipif(platform.system() == "Windows", reason="Windows ignores POSIX mode bits")
def test_create_directory_mode_700(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    mode = oct(bundle.path.stat().st_mode)[-3:]
    assert mode == "700"


# ── write_progress / read_progress round-trip ─────────────────────────────────

def test_write_and_read_progress_round_trip(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    bundle.write_progress({"phase": "running", "current_step": 3})
    prog = bundle.read_progress()
    assert prog["phase"] == "running"
    assert prog["current_step"] == 3


def test_write_progress_merges_not_replaces(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    original = bundle.read_progress()
    bundle.write_progress({"current_step": 7})
    updated = bundle.read_progress()
    # Fields not in updates must still be present
    assert updated["run_id"] == original["run_id"]
    assert updated["current_step"] == 7


def test_write_progress_sets_updated_at(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    before = bundle.read_progress().get("updated_at", "")
    bundle.write_progress({"tokens_used": 100})
    after = bundle.read_progress().get("updated_at", "")
    assert after >= before  # updated_at must be refreshed


def test_read_progress_returns_empty_dict_when_missing(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)  # dir not created
    assert bundle.read_progress() == {}


# ── Atomicity ─────────────────────────────────────────────────────────────────

def test_write_progress_file_always_valid_json(tmp_path: Path) -> None:
    """Progress file must be valid JSON after each write."""
    bundle = _created_bundle(tmp_path)
    for i in range(20):
        bundle.write_progress({"current_step": i})
    raw = (bundle.path / "progress.json").read_text(encoding="utf-8")
    parsed = json.loads(raw)  # must not raise
    assert parsed["current_step"] == 19


def test_write_progress_concurrent_writers(tmp_path: Path) -> None:
    """After concurrent writes the file must still be parseable JSON."""
    bundle = _created_bundle(tmp_path)

    async def _writer(n: int) -> None:
        for i in range(5):
            bundle.write_progress({"tokens_used": n * 10 + i})
            await asyncio.sleep(0)  # yield to other tasks

    async def _run() -> None:
        await asyncio.gather(*[_writer(n) for n in range(5)])

    asyncio.run(_run())

    raw = (bundle.path / "progress.json").read_text(encoding="utf-8")
    parsed = json.loads(raw)  # must not raise
    assert isinstance(parsed, dict)


# ── append_trace / trace.jsonl round-trip ────────────────────────────────────

def test_append_trace_creates_jsonl(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    bundle.append_trace({"ts": "2026-04-26T00:00:00+00:00", "event": "open", "run_id": "x"})
    trace_path = bundle.path / "trace.jsonl"
    assert trace_path.exists()


def test_append_trace_each_line_parseable(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    events = [
        {"event": "open", "run_id": "a"},
        {"event": "step", "step": 1, "tool": "search"},
        {"event": "close", "status": "complete"},
    ]
    for ev in events:
        bundle.append_trace(ev)

    lines = (bundle.path / "trace.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 3
    for line in lines:
        parsed = json.loads(line)
        assert "event" in parsed


def test_append_trace_is_append_only(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    bundle.append_trace({"event": "open"})
    bundle.append_trace({"event": "step", "step": 1})
    bundle.append_trace({"event": "close"})

    lines = (bundle.path / "trace.jsonl").read_text().strip().splitlines()
    events = [json.loads(line)["event"] for line in lines]
    assert events == ["open", "step", "close"]


def test_append_trace_never_raises_on_missing_dir(tmp_path: Path) -> None:
    """trace write on non-existent dir must silently swallow the error."""
    bundle = _bundle(tmp_path)  # no create()
    bundle.append_trace({"event": "open"})  # must not raise


# ── list_artifacts ────────────────────────────────────────────────────────────

def test_list_artifacts_empty_when_dir_missing(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    assert bundle.list_artifacts() == []


def test_list_artifacts_returns_created_files(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    bundle.append_trace({"event": "open"})
    files = bundle.list_artifacts()
    names = {p.name for p in files}
    assert "plan.md" in names
    assert "progress.json" in names
    assert "trace.jsonl" in names


# ── is_empty ─────────────────────────────────────────────────────────────────

def test_is_empty_true_when_dir_missing(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    assert bundle.is_empty() is True


def test_is_empty_false_after_create(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    assert bundle.is_empty() is False


# ── exists / read ─────────────────────────────────────────────────────────────

def test_exists_true_for_created_file(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    assert bundle.exists("plan.md") is True


def test_exists_false_for_missing_file(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    assert bundle.exists("nonexistent.txt") is False


def test_read_returns_correct_bytes(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    (bundle.path / "output.txt").write_bytes(b"hello artifact")
    assert bundle.read("output.txt") == b"hello artifact"


# ── State machine ─────────────────────────────────────────────────────────────

def _force_phase(bundle: ArtifactBundle, phase: str) -> None:
    """Bypass the state machine to set the current phase for test setup."""
    progress_path = bundle.path / "progress.json"
    try:
        data = json.loads(progress_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    data["phase"] = phase
    data["updated_at"] = "2026-01-01T00:00:00+00:00"
    progress_path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("from_phase,to_phase", [
    ("init", "running"),
    ("running", "evaluating"),
    ("running", "complete"),
    ("running", "failed"),
    ("running", "killed"),
    ("evaluating", "complete"),
    ("evaluating", "failed"),
    ("evaluating", "killed"),
])
def test_legal_phase_transition(tmp_path: Path, from_phase: str, to_phase: str) -> None:
    bundle = _created_bundle(tmp_path, suffix=f"_{from_phase}_{to_phase}")
    _force_phase(bundle, from_phase)
    bundle.write_progress({"phase": to_phase})  # must not raise
    assert bundle.read_progress()["phase"] == to_phase


@pytest.mark.parametrize("from_phase,to_phase", [
    ("init", "complete"),
    ("init", "evaluating"),
    ("complete", "running"),
    ("complete", "failed"),
    ("failed", "running"),
    ("killed", "complete"),
])
def test_illegal_phase_transition_raises(tmp_path: Path, from_phase: str, to_phase: str) -> None:
    bundle = _created_bundle(tmp_path, suffix=f"_{from_phase}_{to_phase}_illegal")
    _force_phase(bundle, from_phase)
    with pytest.raises(ValueError, match="Illegal phase transition"):
        bundle.write_progress({"phase": to_phase})


def test_invalid_phase_name_raises(tmp_path: Path) -> None:
    bundle = _created_bundle(tmp_path)
    with pytest.raises(ValueError, match="Invalid phase"):
        bundle.write_progress({"phase": "not_a_real_phase"})


def test_same_phase_update_is_always_allowed(tmp_path: Path) -> None:
    """Updating fields without changing phase must not raise."""
    bundle = _created_bundle(tmp_path)
    bundle.write_progress({"phase": "running"})
    bundle.write_progress({"phase": "running", "tokens_used": 500})  # must not raise
    assert bundle.read_progress()["tokens_used"] == 500


def test_all_phases_are_valid(tmp_path: Path) -> None:
    """Every phase in _VALID_PHASES must appear as a key in _LEGAL_TRANSITIONS."""
    assert _VALID_PHASES == frozenset(_LEGAL_TRANSITIONS.keys())


def test_terminal_phases_have_no_outgoing_transitions() -> None:
    for terminal in ("complete", "failed", "killed"):
        assert len(_LEGAL_TRANSITIONS[terminal]) == 0, terminal
