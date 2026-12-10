"""Frontend check for the login page: every link works, and Back returns to the first step.

The page script runs as strict-mode module code, so an assignment to an
undeclared identifier throws. Runs tests/js/login_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "login_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_login_links_and_back():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
