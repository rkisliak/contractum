"""Make the helper modules next to the tests importable (the repo runs pytest in importlib mode,
which does not put a test directory on ``sys.path``)."""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = str(Path(__file__).parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
