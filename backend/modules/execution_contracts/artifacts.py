"""File-backed run artifacts — ArtifactBundle.

Harness §3 canonical layout:

  data/agent-runs/{YYYY-MM-DD}/{run-id}/
    plan.md         written at create() time; K4 wizard overwrites
    progress.json   atomic phase state machine
    trace.jsonl     append-only event log; one JSON object per line
    output.*        canonical agent output (free-form)
    <anything else the agent writes via tool calls>

All writes are mode 0o600 on files, 0o700 on the directory — artifact
dirs may contain transcripts of secret-shaped tool args.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_VALID_PHASES = frozenset({"init", "running", "evaluating", "complete", "failed", "killed"})

# Directed graph of legal phase transitions.
# Terminal phases map to empty sets (no outgoing edges).
# killed is reachable from any non-terminal phase.
_LEGAL_TRANSITIONS: dict[str, frozenset[str]] = {
    "init":       frozenset({"running", "failed", "killed"}),
    "running":    frozenset({"evaluating", "complete", "failed", "killed"}),
    "evaluating": frozenset({"complete", "failed", "killed"}),
    "complete":   frozenset(),
    "failed":     frozenset(),
    "killed":     frozenset(),
}


class ArtifactBundle:
    """Adapter over a canonical artifact directory for a single agent run.

    Methods
    -------
    create()         mkdir 0o700 + write initial plan.md + progress.json
    write_progress() atomic temp+rename — never writes a partial file
    append_trace()   append-only + fsync — crash leaves a valid prefix
    read_progress()  parse progress.json; returns {} on missing/corrupt
    list_artifacts() list all files in the artifact dir
    is_empty()       True if dir missing or contains no files
    exists(rel)      True if a relative path exists inside the dir
    read(rel)        read bytes for a relative path
    """

    def __init__(self, artifact_dir: Path) -> None:
        self.path = artifact_dir

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def create(self, *, run_id: str, agent_slug: str, agent_definition_hash: str) -> None:
        """Create the artifact directory + initial stub files.

        Idempotent — safe to call if the dir already exists (e.g., restart).
        Does not overwrite plan.md or progress.json if they are already present.
        """
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)

        now_iso = datetime.now(timezone.utc).isoformat()

        plan_path = self.path / "plan.md"
        if not plan_path.exists():
            plan_path.write_text(
                f"# Run {run_id}\nAgent: {agent_slug}\nStarted: {now_iso}\n",
                encoding="utf-8",
            )
            _chmod_safe(plan_path, 0o600)

        progress_path = self.path / "progress.json"
        if not progress_path.exists():
            initial: dict[str, Any] = {
                "run_id": run_id,
                "agent_slug": agent_slug,
                "agent_definition_hash": agent_definition_hash,
                "phase": "init",
                "current_step": 0,
                "tokens_used": 0,
                "tool_calls_used": 0,
                "started_at": now_iso,
                "updated_at": now_iso,
                "ended_at": None,
                "error": None,
            }
            _atomic_write_json(self.path, progress_path, initial)

    # ── Progress ──────────────────────────────────────────────────────────────

    def write_progress(self, updates: dict[str, Any]) -> None:
        """Merge *updates* into progress.json atomically (temp+rename).

        If `phase` is in updates, validates the transition against the
        state machine. Same-phase updates are always allowed.

        Raises ValueError on illegal phase transitions.
        """
        progress_path = self.path / "progress.json"
        try:
            current: dict[str, Any] = json.loads(
                progress_path.read_text(encoding="utf-8")
            )
        except (FileNotFoundError, json.JSONDecodeError):
            current = {}

        if "phase" in updates:
            new_phase = updates["phase"]
            old_phase = current.get("phase", "init")
            if new_phase not in _VALID_PHASES:
                raise ValueError(f"Invalid phase: {new_phase!r}")
            if new_phase != old_phase:
                allowed = _LEGAL_TRANSITIONS.get(old_phase, frozenset())
                if new_phase not in allowed:
                    raise ValueError(
                        f"Illegal phase transition: {old_phase!r} → {new_phase!r}"
                    )

        current.update(updates)
        current["updated_at"] = datetime.now(timezone.utc).isoformat()
        _atomic_write_json(self.path, progress_path, current)

    def read_progress(self) -> dict[str, Any]:
        """Parse and return progress.json. Returns {} if missing or corrupt."""
        try:
            return json.loads(
                (self.path / "progress.json").read_text(encoding="utf-8")
            )
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    # ── Trace ─────────────────────────────────────────────────────────────────

    def append_trace(self, event: dict[str, Any]) -> None:
        """Append one JSON line to trace.jsonl + fsync.

        Never raises — trace writes must not abort the runner.
        Guarantees a valid JSONL prefix on crash (every line is independently
        parseable; fsync before returning).
        """
        try:
            trace_path = self.path / "trace.jsonl"
            line = json.dumps(event, default=str) + "\n"
            with trace_path.open("a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            pass

    # ── Introspection ─────────────────────────────────────────────────────────

    def list_artifacts(self) -> list[Path]:
        """Return all files inside the artifact directory."""
        if not self.path.exists():
            return []
        return [p for p in self.path.iterdir() if p.is_file()]

    def is_empty(self) -> bool:
        if not self.path.exists():
            return True
        return not any(self.path.iterdir())

    def exists(self, rel_path: str) -> bool:
        return (self.path / rel_path).exists()

    def read(self, rel_path: str) -> bytes:
        return (self.path / rel_path).read_bytes()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _atomic_write_json(dir_path: Path, target: Path, data: dict[str, Any]) -> None:
    """Write *data* as JSON to *target* atomically via temp+rename.

    The temp file lives in *dir_path* (same filesystem as *target*) so
    the rename is a single directory-entry swap on POSIX — never partial.
    """
    content = json.dumps(data, indent=2).encode("utf-8")
    fd, tmp_path = tempfile.mkstemp(dir=dir_path, suffix=".tmp")
    try:
        os.write(fd, content)
        os.fsync(fd)
    finally:
        os.close(fd)
    _chmod_safe(Path(tmp_path), 0o600)
    Path(tmp_path).replace(target)


def _chmod_safe(path: Path, mode: int) -> None:
    """chmod, ignoring NotImplementedError on platforms (Windows) that don't support it."""
    try:
        path.chmod(mode)
    except (NotImplementedError, OSError):
        pass
