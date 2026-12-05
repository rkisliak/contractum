"""The term change classifier: one rule table decides minor or breaking, with fixed reasons."""

from __future__ import annotations

import dataclasses
import uuid
from typing import Any

import pytest
from dc_contracts.glossary.compat import (
    CHANGE_ORDER,
    CLASSIFICATION_ORDER,
    RULES,
    SET_FIELDS,
    Classification,
    NoChange,
    classify,
    is_at_least,
    is_lowered,
    next_number,
)
from dc_contracts.glossary.models import CLASSIFICATIONS, GlossaryTermVersion
from dc_contracts.glossary.service import TermContent

pytestmark = pytest.mark.unit

# Columns of a version that are not its content: identity, numbering, state, bookkeeping, the
# decision and the flags. Every other column is content and needs exactly one rule.
NOT_CONTENT = frozenset(
    {
        "id",
        "term_id",
        "major",
        "minor",
        "state",
        "base_version_id",
        "content_sha256",
        "change_type",
        "computed_change",
        "reason_codes",
        "proposed_by",
        "proposed_at",
        "decided_by",
        "decided_at",
        "decision_reason",
        "self_approved",
        "classification_lowered",
        "import_id",
        "meaning_tsv",
        "created_by",
        "created_at",
        "updated_by",
        "updated_at",
    }
)

BASE = TermContent(
    name="Customer ID",
    meaning="The identifier a customer keeps in every system.",
    logical_type="string",
    classification="confidential",
    pii=True,
    owner_type="user",
    owner_id="local:owner",
    format="uuid",
    unit="id",
    synonyms=("Client ID", "Cust ID"),
    examples=("C-1", "C-2"),
    allowed_values=("A", "B"),
    related_term_ids=(uuid.UUID(int=1),),
)


def changed(**overrides: Any) -> TermContent:
    return dataclasses.replace(BASE, **overrides)


def test_every_content_column_has_exactly_one_rule() -> None:
    """Completeness: a new content column without a rule fails here."""
    columns = {column.name for column in GlossaryTermVersion.__table__.columns}
    assert NOT_CONTENT <= columns
    assert set(RULES) == columns - NOT_CONTENT
    # The proposed content carries exactly the same fields, so nothing escapes the table.
    assert set(RULES) == {field.name for field in dataclasses.fields(TermContent)}
    assert set(RULES.values()) <= set(CHANGE_ORDER)
    assert SET_FIELDS <= set(RULES)


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"logical_type": "integer"}, "logical_type_changed"),
        ({"format": "email"}, "format_changed"),
        ({"format": None}, "format_changed"),
        ({"unit": "count"}, "unit_changed"),
        ({"classification": "restricted"}, "classification_changed"),
        ({"pii": False}, "pii_changed"),
        ({"allowed_values": ("A", "B", "C")}, "allowed_values_added"),
        ({"allowed_values": ("A",)}, "allowed_values_removed"),
    ],
)
def test_technical_and_governance_changes_are_breaking(
    overrides: dict[str, Any], reason: str
) -> None:
    result = classify(BASE, changed(**overrides))
    assert result.change == "breaking"
    assert result.reason_codes == (reason,)


def test_an_allowed_value_swapped_is_both_added_and_removed() -> None:
    result = classify(BASE, changed(allowed_values=("A", "C")))
    assert result == Classification(
        change="breaking",
        reason_codes=("allowed_values_added", "allowed_values_removed"),
        lowered=False,
        changed_fields=("allowed_values",),
    )


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"meaning": "Another meaning."}, "meaning_changed"),
        ({"synonyms": ("Client ID",)}, "synonyms_changed"),
        ({"examples": ("C-3",)}, "examples_changed"),
        ({"related_term_ids": ()}, "related_terms_changed"),
        ({"owner_id": "local:other"}, "owner_changed"),
        ({"owner_type": "local_group"}, "owner_changed"),
        ({"name": "Customer Identifier"}, "name_changed"),
    ],
)
def test_meaning_and_ownership_changes_are_minor(overrides: dict[str, Any], reason: str) -> None:
    result = classify(BASE, changed(**overrides))
    assert result.change == "minor"
    assert result.reason_codes == (reason,)
    assert result.lowered is False


def test_one_breaking_field_makes_the_whole_change_breaking() -> None:
    result = classify(BASE, changed(meaning="New.", unit="count", owner_type="local_group"))
    assert result.change == "breaking"
    # Reasons follow the rule table order; the owner's two fields share one reason.
    assert result.reason_codes == ("unit_changed", "meaning_changed", "owner_changed")
    assert result.changed_fields == ("unit", "meaning", "owner_type")


def test_the_owner_moving_to_a_group_gives_one_owner_reason() -> None:
    result = classify(BASE, changed(owner_type="local_group", owner_id="grp-1"))
    assert result.reason_codes == ("owner_changed",)
    assert result.changed_fields == ("owner_type", "owner_id")


def test_identical_content_is_no_change() -> None:
    content = changed()
    with pytest.raises(NoChange):
        classify(BASE, content)


def test_reordering_the_same_values_is_no_change() -> None:
    reordered = changed(
        allowed_values=("B", "A"),
        synonyms=("Cust ID", "Client ID"),
        examples=("C-2", "C-1"),
    )
    with pytest.raises(NoChange):
        classify(BASE, reordered)


def test_a_stored_version_row_classifies_like_the_proposed_content() -> None:
    row = GlossaryTermVersion(
        **{
            field.name: list(value) if isinstance(value, tuple) else value
            for field in dataclasses.fields(TermContent)
            for value in (getattr(BASE, field.name),)
        }
    )
    with pytest.raises(NoChange):
        classify(row, BASE)
    assert classify(row, changed(pii=False)).change == "breaking"


@pytest.mark.parametrize(
    ("base", "proposed", "pii_before", "pii_after", "lowered"),
    [
        ("confidential", "internal", False, False, True),
        ("restricted", "public", False, False, True),
        ("internal", "internal", True, False, True),
        ("internal", "confidential", True, False, True),  # PII yes to no lowers on its own
        ("internal", "confidential", False, False, False),
        ("public", "restricted", False, True, False),
        ("internal", "internal", False, True, False),
        ("internal", "internal", True, True, False),
    ],
)
def test_lowered_is_a_lower_level_or_pii_yes_to_no(
    base: str, proposed: str, pii_before: bool, pii_after: bool, lowered: bool
) -> None:
    before = changed(classification=base, pii=pii_before)
    after = changed(classification=proposed, pii=pii_after, meaning="Moved.")
    assert is_lowered(before, after) is lowered
    assert classify(before, after).lowered is lowered


def test_the_level_order_is_the_stored_order() -> None:
    assert CLASSIFICATION_ORDER == CLASSIFICATIONS
    assert CLASSIFICATIONS == ("public", "internal", "confidential", "restricted")


def test_the_approver_may_raise_but_never_lower() -> None:
    assert is_at_least("minor", "minor")
    assert is_at_least("breaking", "minor")
    assert is_at_least("breaking", "breaking")
    assert not is_at_least("minor", "breaking")


@pytest.mark.parametrize(
    ("major", "minor", "change", "expected"),
    [(1, 0, "minor", (1, 1)), (1, 4, "minor", (1, 5)), (1, 4, "breaking", (2, 0))],
)
def test_the_next_number(major: int, minor: int, change: Any, expected: tuple[int, int]) -> None:
    assert next_number(major, minor, change) == expected
