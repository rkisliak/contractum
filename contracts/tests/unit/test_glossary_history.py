"""The term history projection and the versions and history cursors, without a database.

The projection keeps only the keys of ``HISTORY_FIELDS`` (of ``after`` and its ``version``
snapshot) and only values of the expected type. Both cursors are strict: one position has exactly
one cursor, and anything else is a 422 at ``/query/cursor``.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest
from dc_contracts.glossary.history import (
    HISTORY_FIELDS,
    MAX_CHANGED_FIELDS,
    allowed,
    decode_history_cursor,
    decode_version_cursor,
    encode_history_cursor,
    encode_version_cursor,
    project,
)
from dc_core.problems import ProblemError
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.unit

EVENT = uuid.UUID("019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa")
WHEN = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
ACTOR = {"type": "user", "id": "fake:steward", "display": "Steward Name", "via": "token"}


def entry(after: object) -> Any:
    return project(event_id=EVENT, occurred_at=WHEN, action="a.b", actor=ACTOR, after=after)


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def test_only_allow_listed_keys_survive_at_both_levels() -> None:
    after = {
        "state": "approved",
        "meaning": "secret",
        "review_by": "2027-12-01",
        "replaced_by_term_id": str(EVENT),
        "changed_fields": ["meaning", "unit"],
        "version": {
            "major": 2,
            "minor": 3,
            "state": "approved",
            "change_type": "breaking",
            "classification": "restricted",
            "pii": True,
            "self_approved": True,
            "classification_lowered": False,
            "examples": ["secret"],
            "decision_reason": "secret",
        },
    }
    assert set(allowed(after)) <= set(HISTORY_FIELDS)
    assert "meaning" not in allowed(after)
    assert "version" not in allowed(after)
    assert "examples" not in allowed(after["version"])
    got = entry(after)
    assert (got.actor_type, got.actor_id) == ("user", "fake:steward")
    assert (got.major, got.minor, got.version_state) == (2, 3, "approved")
    assert (got.term_state, got.change_type, got.classification) == (
        "approved",
        "breaking",
        "restricted",
    )
    assert (got.pii, got.self_approved, got.classification_lowered) == (True, True, False)
    assert got.changed_fields == ("meaning", "unit")
    assert got.replaced_by_term_id == EVENT
    assert got.review_by == date(2027, 12, 1)
    assert "secret" not in repr(got)
    assert "Steward Name" not in repr(got)


@pytest.mark.parametrize(
    "after",
    [
        None,
        [],
        "text",
        {"version": "1.0"},
        {
            "state": 1,
            "review_by": "tomorrow",
            "replaced_by_term_id": "not-a-uuid",
            "changed_fields": "meaning",
            "version": {
                "major": True,
                "minor": "1",
                "pii": "yes",
                "self_approved": 1,
                "classification": "x" * 65,
                "state": "",
            },
        },
        {"replaced_by_term_id": 7, "review_by": 20271201},
    ],
)
def test_values_of_an_unexpected_type_are_dropped(after: object) -> None:
    got = entry(after)
    assert (got.major, got.minor, got.term_state, got.version_state) == (None, None, None, None)
    assert (got.pii, got.self_approved, got.classification) == (None, None, None)
    assert (got.replaced_by_term_id, got.review_by, got.changed_fields) == (None, None, ())


def test_changed_field_names_are_text_and_bounded() -> None:
    names = [f"field_{i}" for i in range(MAX_CHANGED_FIELDS + 5)]
    got = entry({"changed_fields": ["unit", 3, None, "", "y" * 65, *names]})
    assert got.changed_fields[0] == "unit"
    assert len(got.changed_fields) == MAX_CHANGED_FIELDS


def test_an_actor_without_fields_is_empty_text() -> None:
    got = project(event_id=EVENT, occurred_at=WHEN, action="a.b", actor={}, after={})
    assert (got.actor_type, got.actor_id) == ("", "")


@given(st.uuids())
def test_version_cursors_round_trip(version_id: uuid.UUID) -> None:
    assert decode_version_cursor(encode_version_cursor(version_id)) == version_id


@given(st.integers(min_value=1, max_value=2**63 - 1))
def test_history_cursors_round_trip(row_id: int) -> None:
    assert decode_history_cursor(encode_history_cursor(row_id)) == row_id


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "%%%",
        b64("h:1"),
        b64(f"v:{str(EVENT).upper()}"),
        b64(f"v:{EVENT}") + "=",
        b64(f"v:{EVENT}x"),
        b64("x" * 200),
        "_-_-",  # not UTF-8 once decoded
    ],
)
def test_bad_version_cursors_are_422(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        decode_version_cursor(raw)
    assert caught.value.status == 422


@pytest.mark.parametrize(
    "raw",
    [
        "",
        b64("h:0"),
        b64("h:-1"),
        b64("h:01"),
        b64("h:1.5"),
        b64("h:١"),  # a non-ASCII digit
        b64(f"v:{EVENT}"),
        b64("h:1") + "A",
        b64("h:" + "9" * 200),
    ],
)
def test_bad_history_cursors_are_422(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        decode_history_cursor(raw)
    assert caught.value.status == 422


def test_a_history_cursor_beyond_a_bigint_is_a_422() -> None:
    assert decode_history_cursor(encode_history_cursor(2**63 - 1)) == 2**63 - 1
    with pytest.raises(ProblemError):
        decode_history_cursor(encode_history_cursor(2**63))
