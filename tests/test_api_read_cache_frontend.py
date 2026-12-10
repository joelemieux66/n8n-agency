"""Frontend checks for the browser read cache in the API client.

The error sync keeps cached reads when it stored nothing, a slow older answer
never replaces a forced Refresh, and the subscriber table stays bounded. All
three live in frontend/js/api.js and can only be checked in JS.

Runs tests/js/api_read_cache_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "api_read_cache_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_api_read_cache_behaviour():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
