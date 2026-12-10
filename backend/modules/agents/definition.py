"""Agent definition — canonical loader/saver for the three-file agent trio.

Spec: docs/specs/d1-agent-resource-bindings.md §11.2 / §11.3

The canonical agent definition is split across:
  data/agents/<slug>.py           — Python source (entrypoint)
  data/agents/<slug>.bindings.yaml — resource bindings (written empty on first read)
  data/agents/<slug>.meta.yaml    — name / description / runtime / model

Legacy agents that only have a .py file are supported via comment-frontmatter
fallback (mirrors builder.py:130-145). The empty bindings sidecar is written
on first read; the meta sidecar is NOT written on first read (it is only
created by explicit PUT operations) so the fallback remains silent.

Sidecar invariant (spec §11.2): every operation that touches one file must
touch all three consistently. This module is the single chokepoint.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from backend.modules.assistant.bindings.schema import AgentBindings

AGENTS_DIR = Path("data/agents")
_SAFE_NAME_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)


def _check_slug(slug: str) -> None:
    if not slug or len(slug) > 64 or not all(c in _SAFE_NAME_CHARS for c in slug):
        raise ValueError(f"invalid agent slug: {slug!r}")


# ── AgentMeta ─────────────────────────────────────────────────────────────────


@dataclass
class AgentMeta:
    name: str = ""
    description: str = ""
    runtime: str = "pydantic"
    model: dict[str, Any] = field(default_factory=dict)
    prompt: str = ""


# ── AgentDefinition ───────────────────────────────────────────────────────────


@dataclass
class AgentDefinition:
    slug: str
    meta: AgentMeta
    code: str
    bindings: AgentBindings


# ── Internal helpers ──────────────────────────────────────────────────────────


def _meta_from_comments(code: str) -> AgentMeta:
    """Parse # name: / # description: / # prompt: from the first comment block.

    Replicates the logic in builder.py:130-145 without importing it.
    """
    result: dict[str, str] = {}
    for line in code.splitlines():
        line = line.strip()
        if not line.startswith("#"):
            break
        for key in ("name", "description", "prompt"):
            prefix = f"# {key}:"
            if line.lower().startswith(prefix):
                result[key] = line[len(prefix):].strip()
    return AgentMeta(
        name=result.get("name", ""),
        description=result.get("description", ""),
        runtime="pydantic",
        model={},
        prompt=result.get("prompt", ""),
    )


def _load_meta(slug: str, *, base: Path) -> AgentMeta | None:
    """Load <slug>.meta.yaml if present; return None for legacy agents."""
    path = base / f"{slug}.meta.yaml"
    if not path.exists():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return None
    return AgentMeta(
        name=raw.get("name", ""),
        description=raw.get("description", ""),
        runtime=raw.get("runtime", "pydantic"),
        model=raw.get("model", {}),
        prompt=raw.get("prompt", ""),
    )


def _write_atomic(path: Path, content: str) -> None:
    """Write *content* to *path* via a temp file + atomic replace."""
    base = path.parent
    base.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(dir=base, prefix=f".{path.name}-", suffix=".tmp")
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    Path(tmp_str).replace(path)


# ── Public API ────────────────────────────────────────────────────────────────


def load_definition(slug: str, *, _base: Path | None = None) -> AgentDefinition:
    """Load the canonical agent definition for *slug*.

    Reads:
      - <slug>.py          (required — FileNotFoundError if absent)
      - <slug>.bindings.yaml  (created empty on first read of a legacy agent)
      - <slug>.meta.yaml   (optional — falls back to comment-parser on miss)

    `_base` is a test seam; callers should omit it.
    """
    _check_slug(slug)
    base = _base if _base is not None else AGENTS_DIR
    py_path = base / f"{slug}.py"
    if not py_path.exists():
        raise FileNotFoundError(f"agent not found: {slug}")

    code = py_path.read_text(encoding="utf-8")

    # Meta: yaml sidecar preferred, comment-parser fallback.
    meta = _load_meta(slug, base=base) or _meta_from_comments(code)
    if not meta.name:
        meta.name = slug

    # Bindings: write empty sidecar on first read of a legacy agent.
    from backend.modules.assistant.bindings.io import BindingsLoadError, load_bindings, save_bindings

    bindings_path = base / f"{slug}.bindings.yaml"
    if not bindings_path.exists():
        # First-read of a legacy agent — write empty sidecar (idempotent).
        empty = AgentBindings()
        save_bindings(slug, empty, _dir=base)
        bindings = empty
    else:
        try:
            bindings = load_bindings(slug, _dir=base)
        except BindingsLoadError as exc:
            raise ValueError(f"bindings load error for {slug}: {exc}") from exc

    return AgentDefinition(slug=slug, meta=meta, code=code, bindings=bindings)


def save_definition(defn: AgentDefinition, *, _base: Path | None = None) -> None:
    """Write all three sidecar files atomically.

    Honors the §11.2 sidecar invariant: all three files are written in a
    single call so rename / delete operations stay consistent.

    `_base` is a test seam; callers should omit it.
    """
    _check_slug(defn.slug)
    base = _base if _base is not None else AGENTS_DIR
    base.mkdir(parents=True, exist_ok=True)

    # 1. Write Python source.
    _write_atomic(base / f"{defn.slug}.py", defn.code)

    # 2. Write meta sidecar.
    meta_dict = {
        "name": defn.meta.name,
        "description": defn.meta.description,
        "runtime": defn.meta.runtime,
        "model": defn.meta.model,
        "prompt": defn.meta.prompt,
    }
    _write_atomic(
        base / f"{defn.slug}.meta.yaml",
        yaml.dump(meta_dict, default_flow_style=False, sort_keys=False),
    )

    # 3. Write bindings sidecar (via io.save_bindings for its write-lock).
    from backend.modules.assistant.bindings.io import save_bindings

    save_bindings(defn.slug, defn.bindings, _dir=base)
