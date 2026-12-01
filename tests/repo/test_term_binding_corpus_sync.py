"""The UI's copy of the glossary binding corpus stays byte-identical to the server's.

The editor recognises a column binding with its own TypeScript copy of the rule in
``dc_odcs.terms`` (``ui/src/features/glossary/picker/termBindings.ts``). Its Vitest suite reads a
copy of the golden corpus, so the two detectors agree only while the copy equals the source.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "shared" / "dc-odcs" / "tests" / "golden" / "term_bindings.json"
COPY = ROOT / "ui" / "src" / "features" / "glossary" / "picker" / "termBindings.golden.json"


def test_ui_binding_corpus_matches_the_server_corpus() -> None:
    assert COPY.read_bytes() == SOURCE.read_bytes(), (
        f"{COPY.relative_to(ROOT)} differs from {SOURCE.relative_to(ROOT)}: "
        "copy the corpus into the UI"
    )
