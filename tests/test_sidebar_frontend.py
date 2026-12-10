"""Frontend check for the sidebar: instance switcher, account button name, dashboards tree,
community module visibility, the theme id and instance colour attribute sinks, and that every
sidebar entry opens a registered view.

Runs tests/js/sidebar_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "sidebar_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_sidebar_state_and_attribute_sinks():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
