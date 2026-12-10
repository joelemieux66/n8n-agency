# runtime package marker — exposes AGENTS_RUNTIME_DIR for sys.path injection.
from pathlib import Path

AGENTS_RUNTIME_DIR = Path(__file__).parent
