"""The strict re-parse in ``copy_with`` refuses an edit whose result is not exactly the change.

Spans come from the source text, so a span that no longer matches the text (an engine whose marks
drift) would damage the document. The re-parse is the proof that never lets that out: an edit that
no longer parses, or parses to something else, is a 422 ``copy-field-not-editable``.
"""

from __future__ import annotations

import pytest
from dc_contracts import notation
from dc_contracts.notation import OdcsAdapter
from dc_core.problems import ProblemError

pytestmark = pytest.mark.unit

ADAPTER = OdcsAdapter()
SOURCE = b"id: x\nversion: 1.0.0\n"


def refused(raw: bytes) -> ProblemError:
    with pytest.raises(ProblemError) as caught:
        ADAPTER.copy_with(raw, "application/yaml", odcs_id=None, version="1.1.0")
    return caught.value


def test_an_edit_that_no_longer_parses_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # The span lands on the key, so the replacement leaves ``"1.1.0"sion: 1.0.0``.
    monkeypatch.setattr(notation, "_yaml_spans", lambda text, fields: {"version": (6, 9, '"')})
    problem = refused(SOURCE)
    assert (problem.status, problem.slug) == (422, "copy-field-not-editable")
    assert "top-level version" in (problem.detail or "")


def test_an_edit_that_parses_to_another_document_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The span lands on the ``id`` value: the text stays valid YAML but the version is unchanged.
    monkeypatch.setattr(notation, "_yaml_spans", lambda text, fields: {"version": (4, 5, "")})
    problem = refused(SOURCE)
    assert (problem.status, problem.slug) == (422, "copy-field-not-editable")
