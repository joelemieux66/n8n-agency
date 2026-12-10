"""Frontend check for the Settings members table: role options and the no-role placeholder.

A member with no workspace role must not render as the first role in the list.
Runs tests/js/org_members_roles_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "org_members_roles_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_member_without_a_workspace_role_shows_a_placeholder():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
