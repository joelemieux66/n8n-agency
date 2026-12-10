"""The notes vault lives at data/workspace; a legacy data/notes moves once on boot."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from backend.modules.notes import storage


def test_legacy_vault_is_renamed_once(tmp_path: Path):
    legacy = tmp_path / "notes"
    new = tmp_path / "workspace"
    legacy.mkdir()
    (legacy / "user").mkdir()
    (legacy / "user" / "hello.md").write_text("# hi", encoding="utf-8")

    with patch.object(storage, "VAULT_DIR", new), patch.object(storage, "LEGACY_VAULT_DIR", legacy):
        assert storage.migrate_legacy_vault() is True
        assert (new / "user" / "hello.md").read_text(encoding="utf-8") == "# hi"
        assert not legacy.exists()
        # Second call is a no-op; a fresh legacy dir never clobbers the workspace.
        legacy.mkdir()
        assert storage.migrate_legacy_vault() is False
        assert legacy.exists() and new.exists()


def test_ensure_vault_scaffolds_harness_layout(tmp_path: Path):
    new = tmp_path / "workspace"
    with patch.object(storage, "VAULT_DIR", new), patch.object(storage, "LEGACY_VAULT_DIR", tmp_path / "nope"):
        storage.ensure_vault()
        for sub in ("user", "agent", "docs", "workflows", "research", "shared", "sessions"):
            assert (new / sub).is_dir(), sub
        assert (new / "README.md").exists()


def test_default_vault_path_is_workspace():
    # conftest's isolate_module_paths patches the live attributes; read the source defaults.
    src = Path(storage.__file__).read_text(encoding="utf-8")
    assert 'VAULT_DIR: Path = Path("data/workspace")' in src
    assert 'LEGACY_VAULT_DIR: Path = Path("data/notes")' in src


def test_layout_includes_skills_and_readme_refresh_only_when_pristine(tmp_path: Path):
    new = tmp_path / "workspace"
    with patch.object(storage, "VAULT_DIR", new), patch.object(storage, "LEGACY_VAULT_DIR", tmp_path / "nope"):
        storage.ensure_vault()
        assert not (new / "skills").exists()  # seeded by skills_seed, never pre-created
        readme = new / "README.md"
        assert "AGENTS.md" in readme.read_text(encoding="utf-8")
        # An operator edit survives every boot.
        readme.write_text("# mine", encoding="utf-8")
        storage.ensure_vault()
        assert readme.read_text(encoding="utf-8") == "# mine"
        # A README still equal to a prior seed is refreshed to the current one.
        prior = "old seed text"
        with patch.object(storage, "_PRIOR_README_SEED_HASHES", frozenset({storage._sha256(prior)})):
            readme.write_text(prior, encoding="utf-8")
            storage.ensure_vault()
            assert readme.read_text(encoding="utf-8") == storage._SEED_README
