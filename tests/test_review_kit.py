"""The review kit in .github/claude-agents: reviewer briefs, the review record the merge gate reads, the benchmark.

Runs tests/js/review_{agents,review,bench}.test.js under node (they need git on PATH too).
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_JS = Path(__file__).parent / "js"


@pytest.mark.skipif(_NODE is None or shutil.which("git") is None, reason="node and git needed")
@pytest.mark.parametrize("suite", ["agents", "review", "bench"])
def test_review_kit(suite):
    res = subprocess.run([_NODE, str(_JS / f"review_{suite}.test.js")], capture_output=True, text=True, timeout=120,
                         cwd=Path(__file__).parent.parent)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
