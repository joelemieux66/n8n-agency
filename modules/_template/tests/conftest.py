"""Make the module importable as a package for its tests. Set AGD_BRIDGE_URL in
the environment before running so `_host` takes its isolated branch and never
imports the host."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
