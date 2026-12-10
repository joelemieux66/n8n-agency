"""Frontend checks for values that reach innerHTML: shared markdown and six views.

Runs tests/js/markdown_safe_check.mjs and tests/js/view_markup_escape_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_JS = Path(__file__).parent / "js"


def _run(harness: str) -> None:
    res = subprocess.run([_NODE, str(_JS / harness)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_shared_markdown_writes_no_markup_from_the_text():
    _run("markdown_safe_check.mjs")


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_view_values_stay_in_their_text_node_or_attribute():
    _run("view_markup_escape_check.mjs")
