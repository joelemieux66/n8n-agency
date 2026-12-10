"""Frontend check for assistant chat rendering: model output never becomes markup.

Runs tests/js/chat_md_check.mjs under node.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_HARNESS = Path(__file__).parent / "js" / "chat_md_check.mjs"


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_assistant_chat_output_is_escaped_before_formatting():
    res = subprocess.run([_NODE, str(_HARNESS)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()
