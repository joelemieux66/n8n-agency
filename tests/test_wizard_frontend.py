"""Frontend checks for the setup wizard (frontend/js/wizard.js).

Runs the tests/js/wizard_*_check.mjs harnesses under node. They load the wizard
against a stub DOM (tests/js/wizard_harness.mjs).
"""

import shutil
import subprocess
from pathlib import Path

import pytest

_NODE = shutil.which("node")
_JS = Path(__file__).parent / "js"


def _run(harness: str) -> None:
    res = subprocess.run([_NODE, str(_JS / harness)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, (res.stdout + res.stderr).strip()


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_wizard_values_cannot_leave_their_attribute():
    """Typed keys and server strings round-trip through every attribute the wizard writes."""
    _run("wizard_escape_check.mjs")


@pytest.mark.skipif(_NODE is None, reason="node not on PATH")
def test_wizard_flow():
    """Path choice, the stack path without Docker, closing and what is left behind."""
    _run("wizard_flow_check.mjs")
