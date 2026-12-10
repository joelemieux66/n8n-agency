"""Frontend checks for the workspace scope in the API client.

The scope is a header the browser remembers, so two of its properties can only
be checked in JS: every request carries the stored scope, and a scope that no
longer exists falls back to fleet-wide instead of 400-ing every request until
the operator clears their storage.

Runs tests/js/workspace_scope_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "workspace_scope_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_workspace_scope_client_behaviour():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
