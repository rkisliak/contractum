"""The UI keeps a byte-identical copy of the picker column golden.

``shared/dc-odcs/tests/golden/picker_columns.json`` holds the ODCS property the contract field
picker writes for each term and ODCS version; the Python tests validate it against the vendored
schemas and the binding extractor. ``ui/src/features/glossary/picker/pickerColumns.golden.json``
is its copy, which the UI test checks ``termToOdcsProperty`` against. A change to one must be
copied to the other in the same commit, or the UI and the server disagree about a bound column.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "shared" / "dc-odcs" / "tests" / "golden" / "picker_columns.json"
COPY = ROOT / "ui" / "src" / "features" / "glossary" / "picker" / "pickerColumns.golden.json"


def test_the_ui_copy_of_the_picker_golden_matches_its_source() -> None:
    assert COPY.read_bytes() == SOURCE.read_bytes(), (
        f"{COPY.relative_to(ROOT)} differs from {SOURCE.relative_to(ROOT)}: "
        "copy the golden into the UI"
    )
