"""Frontend check for the sidebar instance switcher: a hostile id, name, colour or URL stays data.

The switcher is rendered on every view. Runs tests/js/sidebar_instance_escape_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "sidebar_instance_escape_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_instance_values_cannot_leave_their_attribute():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
