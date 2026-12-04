"""The glossary request models and pure helpers, without a database."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, get_args

import pytest
from dc_contracts.api.glossary import (
    GlossaryClassification,
    GlossaryLogicalType,
    GlossaryOwnerType,
)
from dc_contracts.glossary.models import (
    CLASSIFICATIONS,
    LOGICAL_TYPES,
    OWNER_TYPES,
    UNIQUE_PENDING_PROPOSAL_INDEX,
    UNIQUE_VERSION_NUMBER_INDEX,
    GlossaryTermVersion,
)
from dc_contracts.glossary.service import (
    TermContent,
    add_months,
    chosen_change,
    map_glossary_integrity_error,
    parse_version_ref,
    review_date,
    stable_url,
)
from dc_core.problems import ProblemError
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.unit


def test_the_api_enums_equal_the_stored_value_lists() -> None:
    assert get_args(GlossaryLogicalType) == LOGICAL_TYPES
    assert get_args(GlossaryClassification) == CLASSIFICATIONS
    assert get_args(GlossaryOwnerType) == OWNER_TYPES


@pytest.mark.parametrize(
    ("ref", "parsed"),
    [
        ("1", (1, None)),
        ("1.0", (1, 0)),
        ("12.34", (12, 34)),
        ("999999999.999999999", (999999999, 999999999)),
        ("0", None),
        ("01", None),
        ("1.00", None),
        ("1.", None),
        (".1", None),
        ("1.0.0", None),
        ("-1", None),
        ("+1", None),
        ("1000000000", None),
        ("1 ", None),
        ("latest", None),
        ("١", None),  # a non-ASCII digit never parses
    ],
)
def test_version_refs_are_canonical_major_or_major_minor(
    ref: str, parsed: tuple[int, int | None] | None
) -> None:
    assert parse_version_ref(ref) == parsed


@pytest.mark.parametrize(
    ("day", "months", "expected"),
    [
        (date(2026, 12, 1), 12, date(2027, 12, 1)),
        (date(2028, 2, 29), 12, date(2029, 2, 28)),
        (date(2026, 1, 31), 1, date(2026, 2, 28)),
        (date(2026, 11, 30), 3, date(2027, 2, 28)),
    ],
)
def test_add_months_clamps_to_the_end_of_the_month(day: date, months: int, expected: date) -> None:
    assert add_months(day, months) == expected


def test_the_review_date_defaults_to_twelve_months_and_refuses_the_past() -> None:
    today = date(2026, 12, 1)
    assert review_date(None, today) == date(2027, 12, 1)
    assert review_date(today, today) == today
    with pytest.raises(ProblemError) as refused:
        review_date(date(2026, 11, 30), today)
    assert refused.value.status == 422
    assert refused.value.extensions["errors"][0]["pointer"] == "/body/review_by"


def test_the_content_digest_is_stable_and_covers_every_field() -> None:
    base = TermContent(
        name="Customer ID",
        meaning="m",
        logical_type="string",
        classification="internal",
        pii=True,
        owner_type="user",
        owner_id="local:x",
    )
    assert base.digest() == TermContent(**base.__dict__).digest()
    assert len(base.digest()) == 64
    changed = {
        "name": "Customer Key",
        "meaning": "n",
        "logical_type": "integer",
        "classification": "public",
        "pii": False,
        "owner_type": "local_group",
        "owner_id": "local:y",
        "format": "uuid",
        "unit": "kg",
        "synonyms": ("a",),
        "examples": ("b",),
        "allowed_values": ("c",),
        "related_term_ids": (uuid.UUID(int=1),),
    }
    assert set(changed) == set(base.__dict__)
    digests = {
        TermContent(**{**base.__dict__, key: value}).digest() for key, value in changed.items()
    }
    assert len(digests) == len(changed)
    assert base.digest() not in digests


def test_the_stable_url_names_the_major_only() -> None:
    term = uuid.UUID(int=7)
    assert stable_url(term, 3) == f"/api/v1/glossary/terms/{term}/versions/3"


def _integrity_error(constraint: str | None) -> IntegrityError:
    class Diag:
        constraint_name = constraint

    class Orig(Exception):
        diag = Diag()

    return IntegrityError("INSERT", {}, Orig())


def test_only_the_pending_proposal_index_maps_to_a_409() -> None:
    mapped = map_glossary_integrity_error(_integrity_error(UNIQUE_PENDING_PROPOSAL_INDEX))
    assert mapped is not None
    assert (mapped.status, mapped.slug) == (409, "term-has-pending-proposal")
    for other in (UNIQUE_VERSION_NUMBER_INDEX, "something_else", None):
        assert map_glossary_integrity_error(_integrity_error(other)) is None


@pytest.mark.parametrize(
    ("computed", "chosen", "expected"),
    [
        ("minor", None, "minor"),
        ("minor", "minor", "minor"),
        ("minor", "breaking", "breaking"),
        ("breaking", None, "breaking"),
        ("breaking", "breaking", "breaking"),
    ],
)
def test_the_approver_takes_the_floor_or_raises_it(
    computed: str, chosen: Any, expected: str
) -> None:
    assert chosen_change(GlossaryTermVersion(computed_change=computed), chosen) == expected


def test_the_approver_never_lowers_a_breaking_change_and_a_new_term_takes_no_type() -> None:
    with pytest.raises(ProblemError) as lowered:
        chosen_change(GlossaryTermVersion(computed_change="breaking"), "minor")
    assert (lowered.value.status, lowered.value.slug) == (422, "change-type-too-low")
    assert chosen_change(GlossaryTermVersion(computed_change="new"), None) == "minor"
    with pytest.raises(ProblemError) as typed:
        chosen_change(GlossaryTermVersion(computed_change="new"), "breaking")
    assert typed.value.status == 422
    assert [e["pointer"] for e in typed.value.extensions["errors"]] == ["/body/change_type"]
