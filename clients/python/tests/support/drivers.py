"""Optional database drivers in tests: skip without the extra, or fail when every extra is required.

``require_driver("psycopg")`` returns the module. Without the extra the test skips, unless
``CONTRACTUM_REQUIRE_ALL_EXTRAS=1`` (set by the combined coverage script) asks for every extra:
then the missing driver fails the run instead of skipping quietly.
"""

from __future__ import annotations

import importlib
import os
from types import ModuleType

import pytest

REQUIRE_ALL_EXTRAS = "CONTRACTUM_REQUIRE_ALL_EXTRAS"


def require_driver(module_name: str) -> ModuleType:
    """The imported driver module; a skip without it, or an ImportError when extras are required."""
    if os.environ.get(REQUIRE_ALL_EXTRAS) == "1":
        return importlib.import_module(module_name)
    return pytest.importorskip(module_name)
