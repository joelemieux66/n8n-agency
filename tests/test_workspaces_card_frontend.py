"""Frontend check for the Settings workspaces card: hostile names and colours stay data.

A workspace name or colour is rendered into attributes and inline handlers for every
user who opens Settings. Runs tests/js/workspaces_card_escape_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "workspaces_card_escape_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_workspace_name_and_colour_cannot_leave_their_attribute():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
