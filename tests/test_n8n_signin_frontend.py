"""Frontend check for "Sign in to n8n": a `$NAME` address is resolved by the server, then safeUrl() and new URL().

Runs tests/js/n8n_signin_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "n8n_signin_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_sign_in_to_n8n_resolves_a_reference():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
