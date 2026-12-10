"""Tests for D1 Step 3 — canonical agent definition loader.

Spec: docs/specs/d1-agent-resource-bindings.md §11.3

Coverage:
  - load_definition: reads .py + .bindings.yaml + .meta.yaml
  - load_definition: missing meta.yaml falls back to comment-parser
  - load_definition: missing bindings.yaml writes empty sidecar on first read
  - load_definition: second load does NOT rewrite sidecar (idempotent)
  - save_definition: writes all three files
  - load_definition: FileNotFoundError when .py is absent
"""

from __future__ import annotations

from pathlib import Path

import pytest

AGENT_CODE = """\
# name: Test Agent
# description: A test agent for unit tests
# prompt: Hello
from pydantic_ai import Agent
agent = Agent("anthropic:claude-haiku-4-5", system_prompt="test")
"""

AGENT_CODE_NO_COMMENTS = """\
from pydantic_ai import Agent
agent = Agent("anthropic:claude-haiku-4-5", system_prompt="plain")
"""

BINDINGS_YAML = """\
databases: []
containers: []
secrets: []
mcps: []
knowledge: []
"""


@pytest.fixture
def tmp_dir(tmp_path: Path) -> Path:
    return tmp_path


def test_load_definition_with_comments(tmp_dir: Path) -> None:
    """Reads code + meta from comment-frontmatter when no .meta.yaml exists."""
    (tmp_dir / "myagent.py").write_text(AGENT_CODE, encoding="utf-8")

    from backend.modules.agents.definition import load_definition

    defn = load_definition("myagent", _base=tmp_dir)
    assert defn.slug == "myagent"
    assert defn.meta.name == "Test Agent"
    assert defn.meta.description == "A test agent for unit tests"
    assert defn.code == AGENT_CODE


def test_load_definition_writes_empty_bindings_on_first_read(tmp_dir: Path) -> None:
    """Missing .bindings.yaml is created empty on first load (legacy migration)."""
    (tmp_dir / "legacy.py").write_text(AGENT_CODE, encoding="utf-8")

    from backend.modules.agents.definition import load_definition

    bindings_path = tmp_dir / "legacy.bindings.yaml"
    assert not bindings_path.exists()

    defn = load_definition("legacy", _base=tmp_dir)

    # After load, empty sidecar should exist.
    assert bindings_path.exists()
    assert defn.bindings.databases == []
    assert defn.bindings.secrets == []


def test_load_definition_idempotent_second_load(tmp_dir: Path) -> None:
    """Second load must NOT rewrite the sidecar — only first-read triggers write."""
    (tmp_dir / "idem.py").write_text(AGENT_CODE, encoding="utf-8")

    from backend.modules.agents.definition import load_definition

    load_definition("idem", _base=tmp_dir)
    bindings_path = tmp_dir / "idem.bindings.yaml"
    mtime_after_first = bindings_path.stat().st_mtime

    # Touch nothing; load again.
    load_definition("idem", _base=tmp_dir)
    mtime_after_second = bindings_path.stat().st_mtime

    # File must not have been rewritten (mtime unchanged).
    assert mtime_after_first == mtime_after_second


def test_load_definition_reads_meta_yaml_when_present(tmp_dir: Path) -> None:
    """When .meta.yaml exists, it takes precedence over comment-parser."""
    import yaml

    (tmp_dir / "meta_agent.py").write_text(AGENT_CODE_NO_COMMENTS, encoding="utf-8")
    meta = {"name": "Meta Name", "description": "From meta file", "runtime": "pydantic", "model": {}, "prompt": ""}
    (tmp_dir / "meta_agent.meta.yaml").write_text(yaml.dump(meta), encoding="utf-8")
    (tmp_dir / "meta_agent.bindings.yaml").write_text(BINDINGS_YAML, encoding="utf-8")

    from backend.modules.agents.definition import load_definition

    defn = load_definition("meta_agent", _base=tmp_dir)
    assert defn.meta.name == "Meta Name"
    assert defn.meta.description == "From meta file"


def test_load_definition_missing_py_raises(tmp_dir: Path) -> None:
    """FileNotFoundError when the .py file is absent."""
    from backend.modules.agents.definition import load_definition

    with pytest.raises(FileNotFoundError):
        load_definition("nonexistent", _base=tmp_dir)


def test_save_definition_writes_all_three_files(tmp_dir: Path) -> None:
    """save_definition() writes .py, .meta.yaml, and .bindings.yaml."""
    from backend.modules.agents.definition import AgentDefinition, AgentMeta, load_definition, save_definition
    from backend.modules.assistant.bindings.schema import AgentBindings, SecretBinding

    defn = AgentDefinition(
        slug="saved_agent",
        meta=AgentMeta(name="Saved", description="Test save"),
        code=AGENT_CODE,
        bindings=AgentBindings(
            secrets=[SecretBinding(alias="tok", ref="$API_TOKEN")]
        ),
    )

    save_definition(defn, _base=tmp_dir)

    assert (tmp_dir / "saved_agent.py").exists()
    assert (tmp_dir / "saved_agent.meta.yaml").exists()
    assert (tmp_dir / "saved_agent.bindings.yaml").exists()

    # Round-trip: load what was saved.
    loaded = load_definition("saved_agent", _base=tmp_dir)
    assert loaded.meta.name == "Saved"
    assert loaded.code == AGENT_CODE
    assert loaded.bindings.secrets[0].alias == "tok"
    assert loaded.bindings.secrets[0].ref == "$API_TOKEN"
