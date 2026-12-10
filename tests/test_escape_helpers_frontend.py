"""Frontend check: one set of HTML escape helpers.

Views used to carry their own `esc`, and most copies left quotes alone while being
used inside attributes. `frontend/js/lib/html.js` is the only definition now.
Runs tests/js/escape_helpers_check.mjs under node: it fails when a file under
`frontend/js` defines an escape helper again, and it runs the shared helpers
against hostile values. It also checks `safeUrl()` (http, https and relative link
targets only) and fails when an `href="${...}"` skips it without being listed as
reviewed.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "escape_helpers_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_views_use_the_shared_escape_helpers():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
