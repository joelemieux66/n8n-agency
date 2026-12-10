"""D1 — Bindings file I/O.

Spec: docs/specs/d1-agent-resource-bindings.md §6

Reads and writes `data/agents/<slug>.bindings.yaml`. Missing file → empty
AgentBindings. Malformed YAML → BindingsLoadError with path + error detail.
Writes are atomic: write to a `.tmp` sidecar then `Path.replace()` so a reader
catching mid-write is impossible on any POSIX or Windows NTFS volume.
"""

from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

import yaml

from backend.modules.assistant.bindings.schema import AgentBindings

_write_lock = threading.Lock()
_AGENTS_DIR = Path("data/agents")


class BindingsLoadError(Exception):
    """Raised when a bindings YAML file exists but cannot be parsed."""


def load_bindings(slug: str, *, _dir: Path | None = None) -> AgentBindings:
    """Load `data/agents/<slug>.bindings.yaml` and return a validated AgentBindings.

    Missing file is not an error — returns AgentBindings() (all empty lists).
    Malformed YAML or schema violation raises BindingsLoadError.
    `_dir` is a test seam; callers should omit it.
    """
    base = _dir if _dir is not None else _AGENTS_DIR
    path = base / f"{slug}.bindings.yaml"
    if not path.exists():
        return AgentBindings()
    text = path.read_text(encoding="utf-8")
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise BindingsLoadError(f"{path}: {exc}") from exc
    try:
        return AgentBindings.model_validate(raw)
    except Exception as exc:
        raise BindingsLoadError(f"{path}: {exc}") from exc


def save_bindings(slug: str, bindings: AgentBindings, *, _dir: Path | None = None) -> None:
    """Atomically write bindings to `data/agents/<slug>.bindings.yaml`.

    Uses a `.tmp` sidecar + `Path.replace()` so concurrent readers never see a
    partial write. Creates the parent directory if it doesn't exist.
    `_dir` is a test seam; callers should omit it.

    On Windows, a concurrent reader holding the destination open can make
    `Path.replace()` raise a transient `PermissionError`. Retry a bounded
    number of times while holding the write lock, and always unlink the
    temporary file on failure so no orphans accumulate.
    """
    base = _dir if _dir is not None else _AGENTS_DIR
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{slug}.bindings.yaml"
    data = bindings.model_dump()
    content = yaml.dump(data, default_flow_style=False, sort_keys=False)
    fd, tmp_str = tempfile.mkstemp(dir=base, prefix=f".{slug}-", suffix=".yaml.tmp")
    tmp_path = Path(tmp_str)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        with _write_lock:
            for attempt in range(3):
                try:
                    tmp_path.replace(path)
                    return
                except PermissionError:
                    if attempt == 2:
                        raise
                    import time
                    time.sleep(0.05 * (attempt + 1))
    finally:
        # Clean up the temp file if it still exists (i.e. replace failed).
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
