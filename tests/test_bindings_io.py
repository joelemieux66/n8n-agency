"""Tests for D1 bindings file I/O (backend/modules/assistant/bindings/io.py).

Coverage:
  - Missing file → empty AgentBindings (no error)
  - Valid YAML round-trips through load_bindings
  - save_bindings + load_bindings round-trip preserves all fields
  - Atomic write: concurrent writers don't corrupt a concurrent reader
  - Malformed YAML → BindingsLoadError with path detail
  - Schema violation → BindingsLoadError
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
import yaml

from backend.modules.assistant.bindings.io import BindingsLoadError, load_bindings, save_bindings
from backend.modules.assistant.bindings.schema import (
    AgentBindings,
    KnowledgeBinding,
    MCPBinding,
    SecretBinding,
)

# ── Missing file ──────────────────────────────────────────────────────────────

def test_load_missing_file_returns_empty_bindings(tmp_path: Path) -> None:
    result = load_bindings("nonexistent_agent", _dir=tmp_path)
    assert result == AgentBindings()
    assert result.secrets == []
    assert result.knowledge == []


# ── Valid file ────────────────────────────────────────────────────────────────

def test_load_valid_file(tmp_path: Path) -> None:
    content = {
        "secrets": [{"alias": "api_key", "ref": "$MY_KEY", "scope": "chat"}],
        "mcps": [],
        "knowledge": [{"alias": "kb", "source_id": 1, "mode": "read"}],
        "databases": [],
        "containers": [],
    }
    (tmp_path / "my_agent.bindings.yaml").write_text(
        yaml.dump(content), encoding="utf-8"
    )
    result = load_bindings("my_agent", _dir=tmp_path)
    assert len(result.secrets) == 1
    assert result.secrets[0].alias == "api_key"
    assert result.secrets[0].ref == "$MY_KEY"
    assert result.secrets[0].scope == "chat"
    assert len(result.knowledge) == 1
    assert result.knowledge[0].alias == "kb"
    assert result.knowledge[0].source_id == 1
    assert result.knowledge[0].mode == "read"


def test_load_empty_categories(tmp_path: Path) -> None:
    content = {"databases": [], "containers": [], "secrets": [], "mcps": [], "knowledge": []}
    (tmp_path / "empty_agent.bindings.yaml").write_text(
        yaml.dump(content), encoding="utf-8"
    )
    result = load_bindings("empty_agent", _dir=tmp_path)
    assert result == AgentBindings()


def test_load_empty_yaml_file_returns_empty_bindings(tmp_path: Path) -> None:
    (tmp_path / "blank.bindings.yaml").write_text("", encoding="utf-8")
    result = load_bindings("blank", _dir=tmp_path)
    assert result == AgentBindings()


# ── Round-trip ────────────────────────────────────────────────────────────────

def test_save_load_round_trip(tmp_path: Path) -> None:
    bindings = AgentBindings(
        secrets=[SecretBinding(alias="anthropic_api_key", ref="$ANTHROPIC_API_KEY", scope="chat")],
        mcps=[MCPBinding(alias="dev_mcp", slug="agenius-dev-mcp")],
        knowledge=[KnowledgeBinding(alias="errors_recent", source_id=1, mode="read")],
    )
    save_bindings("triage", bindings, _dir=tmp_path)
    loaded = load_bindings("triage", _dir=tmp_path)
    assert loaded == bindings


def test_save_overwrites_existing(tmp_path: Path) -> None:
    b1 = AgentBindings(secrets=[SecretBinding(alias="key_a", ref="$KEY_A")])
    save_bindings("agent", b1, _dir=tmp_path)

    b2 = AgentBindings(secrets=[SecretBinding(alias="key_b", ref="$KEY_B")])
    save_bindings("agent", b2, _dir=tmp_path)

    loaded = load_bindings("agent", _dir=tmp_path)
    assert len(loaded.secrets) == 1
    assert loaded.secrets[0].alias == "key_b"


def test_save_creates_parent_dir(tmp_path: Path) -> None:
    nested = tmp_path / "deep" / "dir"
    save_bindings("agent", AgentBindings(), _dir=nested)
    assert (nested / "agent.bindings.yaml").exists()


# ── Atomic write ──────────────────────────────────────────────────────────────

def test_atomic_write_no_corruption_under_concurrent_writers(tmp_path: Path) -> None:
    """Many threads writing simultaneously must not leave a corrupt file.

    Each thread saves a distinct single-secret bindings; after all threads
    finish, the file must still load cleanly (no partial-write corruption).
    """
    errors: list[Exception] = []

    def writer(i: int) -> None:
        try:
            b = AgentBindings(
                secrets=[SecretBinding(alias=f"key_{i}", ref=f"$KEY_{i}")]
            )
            save_bindings("shared_agent", b, _dir=tmp_path)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == [], f"Writer threads raised: {errors}"
    # File must be parseable regardless of which write won the race
    result = load_bindings("shared_agent", _dir=tmp_path)
    assert isinstance(result, AgentBindings)
    assert len(result.secrets) == 1  # exactly one writer's data


# ── Malformed YAML → BindingsLoadError ────────────────────────────────────────

def test_malformed_yaml_raises_bindings_load_error(tmp_path: Path) -> None:
    (tmp_path / "bad.bindings.yaml").write_text(
        "secrets: [unterminated: {", encoding="utf-8"
    )
    with pytest.raises(BindingsLoadError) as exc_info:
        load_bindings("bad", _dir=tmp_path)
    assert "bad.bindings.yaml" in str(exc_info.value)


def test_schema_violation_raises_bindings_load_error(tmp_path: Path) -> None:
    """A valid YAML dict that fails Pydantic validation must raise BindingsLoadError."""
    content = {
        "secrets": [{"alias": "123invalid", "ref": "$KEY"}],  # alias fails ALIAS_RE
    }
    (tmp_path / "invalid_schema.bindings.yaml").write_text(
        yaml.dump(content), encoding="utf-8"
    )
    with pytest.raises(BindingsLoadError) as exc_info:
        load_bindings("invalid_schema", _dir=tmp_path)
    assert "invalid_schema.bindings.yaml" in str(exc_info.value)


def test_bindings_load_error_is_exception() -> None:
    exc = BindingsLoadError("data/agents/foo.bindings.yaml: bad YAML")
    assert isinstance(exc, Exception)


# ── Fixture file ──────────────────────────────────────────────────────────────

def test_error_triage_fixture_is_valid() -> None:
    """The error_triage bindings file of the retired subprocess agent still parses against the schema."""
    fixture = Path(__file__).parent / "fixtures" / "agents" / "error_triage.bindings.yaml"
    if not fixture.exists():
        pytest.skip("error_triage fixture not found")
    result = load_bindings("error_triage", _dir=fixture.parent)
    assert len(result.secrets) == 1
    assert result.secrets[0].alias == "anthropic_api_key"
    assert len(result.knowledge) == 1
    assert result.knowledge[0].alias == "errors_recent"


# ── Windows transient PermissionError on replace ─────────────────────────────


def test_transient_permission_error_is_retried(tmp_path: Path, monkeypatch) -> None:
    """First replace raises like an NTFS sharing violation; the retry succeeds."""
    original = Path.replace
    calls = {"n": 0}

    def flaky(self, target):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError(13, "Access is denied")
        return original(self, target)

    monkeypatch.setattr(Path, "replace", flaky)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    save_bindings("agent", AgentBindings(secrets=[SecretBinding(alias="k", ref="$K")]), _dir=tmp_path)

    assert calls["n"] == 2
    assert load_bindings("agent", _dir=tmp_path).secrets[0].alias == "k"
    assert list(tmp_path.glob("*.tmp")) == []


def test_persistent_permission_error_raises_without_orphan(tmp_path: Path, monkeypatch) -> None:
    def denied(self, target):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(Path, "replace", denied)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    with pytest.raises(PermissionError):
        save_bindings("agent", AgentBindings(), _dir=tmp_path)

    assert list(tmp_path.glob("*.tmp")) == []
    assert not (tmp_path / "agent.bindings.yaml").exists()
