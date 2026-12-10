"""Test setup: make the module package importable from the repo's modules/ dir.

AGD_BRIDGE_URL and AGD_MODULE_DATA_DIR must be set in the ENVIRONMENT before the
package is imported (pytest imports it while resolving this conftest). CI and the
repo docs run:

    AGD_BRIDGE_URL=http://127.0.0.1:9/x AGD_MODULE_DATA_DIR=<tmp> \
      pytest --import-mode=importlib modules/youtube-research/tests -q

AGD_BRIDGE_URL routes _host.py down its ISOLATED branch so the module never
imports the host (`backend`); AGD_MODULE_DATA_DIR keeps jobs.db in a temp dir.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
