"""Frontend check for the admin token unlock on an open install (edge mode, gate off).

The token is checked with the server, kept in page memory only, and sent as a
header on same-origin /api/ requests: never in storage, a URL, a cookie, the
console or the WebSocket. Runs tests/js/admin_unlock_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "admin_unlock_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_admin_token_unlock_flow():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
