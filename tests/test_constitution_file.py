"""AGENTS.md lives at the workspace root: seeded on boot, migrated from the
legacy data/baseline/baseline.md once, refreshed only while pristine, and read
and written through the existing baseline API."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from backend.modules.assistant.baseline import loader
from backend.modules.assistant.baseline.seed import render_seed
from backend.modules.notes import storage
from backend.modules.notes.parser import parse_frontmatter


@pytest.fixture()
def legacy(tmp_path, monkeypatch):
    p = tmp_path / "baseline" / "baseline.md"
    monkeypatch.setattr(loader, "LEGACY_BASELINE", p)
    return p


async def test_seed_is_written_at_the_workspace_root(legacy):
    await loader.ensure_baseline()
    agents = storage.VAULT_DIR / "AGENTS.md"
    assert agents.is_file()
    fm, body = parse_frontmatter(agents.read_text(encoding="utf-8"))
    assert "skills/" in body and "workspace_read" in body
    assert (await loader.read())["content"]


async def test_legacy_baseline_is_migrated_once(legacy):
    legacy.parent.mkdir(parents=True)
    legacy.write_text("---\nversion: 1\n---\n# Mine\n", encoding="utf-8")
    await loader.ensure_baseline()
    agents = storage.VAULT_DIR / "AGENTS.md"
    assert "# Mine" in agents.read_text(encoding="utf-8")
    # Never re-migrated or reseeded over an existing file.
    legacy.write_text("---\nversion: 1\n---\n# Other\n", encoding="utf-8")
    await loader.ensure_baseline()
    assert "# Mine" in agents.read_text(encoding="utf-8")


async def test_pristine_refresh_never_clobbers_edits(legacy, monkeypatch):
    storage.ensure_vault()
    agents = storage.VAULT_DIR / "AGENTS.md"
    old_seed = "---\nversion: 1\n---\n# Old seed body\n"
    _, old_body = parse_frontmatter(old_seed)
    monkeypatch.setattr(loader, "_PRIOR_BASELINE_BODY_HASHES",
                        frozenset({hashlib.sha256(old_body.encode("utf-8")).hexdigest()}))
    # Pristine prior seed at version 1 -> refreshed to the current seed.
    agents.write_text(old_seed, encoding="utf-8")
    await loader.ensure_baseline()
    assert parse_frontmatter(agents.read_text(encoding="utf-8"))[1] == parse_frontmatter(render_seed())[1]
    # Same body but saved through the editor (version bumped) -> untouched.
    agents.write_text(old_seed.replace("version: 1", "version: 2"), encoding="utf-8")
    await loader.ensure_baseline()
    assert "# Old seed body" in agents.read_text(encoding="utf-8")
    # Edited body at version 1 -> untouched.
    agents.write_text("---\nversion: 1\n---\n# Custom\n", encoding="utf-8")
    await loader.ensure_baseline()
    assert "# Custom" in agents.read_text(encoding="utf-8")


async def test_write_updates_the_workspace_file(legacy):
    await loader.ensure_baseline()
    current = await loader.read()
    await loader.write(current["version"], current["content"] + "\n\n## Local\n\nBe brief.\n", [])
    assert "Be brief." in (storage.VAULT_DIR / "AGENTS.md").read_text(encoding="utf-8")
    assert Path(loader._path_for("acme")) == storage.VAULT_DIR / "AGENTS.md"
