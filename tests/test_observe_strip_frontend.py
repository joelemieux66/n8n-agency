"""Frontend check: the Observe metrics strip names the source of every number.

Runs tests/js/observe_strip_check.mjs under node against
`frontend/js/lib/observe-strip.js`: n8n or traces per card, the reason n8n was
not used, and "n/a" for a null number.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "observe_strip_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_strip_cards_name_their_source():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
