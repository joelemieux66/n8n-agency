"""The assistant's workspace_* tools: sandboxed reads and writes over the Harness
vault, shipped on the same tool list as the n8n tools, with writes audited."""

from __future__ import annotations

import logging

import pytest

from backend.modules.assistant import tools
from backend.modules.assistant.workspace_tools import WORKSPACE_TOOL_DEFINITIONS, execute_workspace_tool
from backend.modules.notes import storage

pytestmark = pytest.mark.usefixtures("test_db")


def test_workspace_tools_are_on_the_shared_tool_list():
    names = {t["function"]["name"] for t in tools.TOOL_DEFINITIONS}
    assert {t["function"]["name"] for t in WORKSPACE_TOOL_DEFINITIONS} <= names
    assert tools.WORKSPACE_WRITE_TOOLS == {"workspace_write", "workspace_append", "workspace_archive"}


async def test_write_read_append_list_search_archive_round_trip():
    assert "Wrote agent/triage/wf-1.md" in await execute_workspace_tool(
        "workspace_write", {"path": "agent/triage/wf-1.md", "content": "# Triage\n\nroot cause: timeout"})
    assert "root cause: timeout" in await execute_workspace_tool("workspace_read", {"path": "agent/triage/wf-1.md"})
    assert "Appended" in await execute_workspace_tool(
        "workspace_append", {"path": "agent/triage/wf-1.md", "content": "fix: raise the timeout"})
    body = await execute_workspace_tool("workspace_read", {"path": "agent/triage/wf-1.md"})
    assert body.endswith("fix: raise the timeout")
    listing = await execute_workspace_tool("workspace_list", {"path": "agent/"})
    assert "agent/triage/wf-1.md" in listing
    found = await execute_workspace_tool("workspace_search", {"query": "timeout"})
    assert "agent/triage/wf-1.md" in found
    assert "Archived agent/triage/wf-1.md" in await execute_workspace_tool(
        "workspace_archive", {"path": "agent/triage/wf-1.md"})
    assert "File not found" in await execute_workspace_tool("workspace_read", {"path": "agent/triage/wf-1.md"})
    assert not (storage.VAULT_DIR / "agent" / "triage" / "wf-1.md").exists()


@pytest.mark.parametrize("bad", ["../etc/passwd", "agent/../../x.md", "a\\b.md"])
async def test_paths_never_escape_the_vault(bad):
    out = await execute_workspace_tool("workspace_write", {"path": bad, "content": "x"})
    assert out.startswith("Invalid path")
    out = await execute_workspace_tool("workspace_read", {"path": bad})
    assert out.startswith("Invalid path")


async def test_execute_tool_dispatches_and_audits_writes(caplog):
    with caplog.at_level(logging.WARNING, logger="agd.audit"):
        out = await tools.execute_tool("workspace_write", {"path": "agent/scratch.md", "content": "hello"})
    assert out.startswith("Wrote agent/scratch.md")
    lines = [r.getMessage() for r in caplog.records if "assistant.tool.invoked" in r.getMessage()]
    assert lines and "workspace_write" in lines[0] and "agent/scratch.md" in lines[0]
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="agd.audit"):
        assert "hello" == await tools.execute_tool("workspace_read", {"path": "agent/scratch.md"})
    assert not [r for r in caplog.records if "assistant.tool.invoked" in r.getMessage()]


async def test_unknown_workspace_tool_and_missing_file():
    assert "Unknown workspace tool" in await execute_workspace_tool("workspace_nope", {})
    assert "File not found" in await execute_workspace_tool("workspace_archive", {"path": "agent/none.md"})
    assert "No files found under nothing/." == await execute_workspace_tool("workspace_list", {"path": "nothing/"})
