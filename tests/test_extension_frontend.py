import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="node unavailable")
def test_community_fetch_sandbox_and_execution_links():
    subprocess.run(["node", str(Path(__file__).parent / "js" / "extension_boundaries.mjs")],
                   check=True, timeout=30)
