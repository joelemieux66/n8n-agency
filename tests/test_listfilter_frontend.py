"""Frontend check for the long-list helper (search, filters, CSV) used at fleet scale.

Runs tests/js/listfilter_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "listfilter_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_csv_round_trips_and_the_filter_bar_escapes():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
