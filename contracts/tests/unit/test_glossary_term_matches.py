"""The column look-alike match and its request caps, without a database."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from dc_contracts.api.glossary import GlossaryTermMatchesIn
from dc_contracts.glossary.keys import term_key
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermVersion
from dc_contracts.glossary.term_matches import (
    MAX_MATCH_COLUMN_CHARS,
    MAX_MATCH_COLUMNS,
    MAX_TERMS_PER_COLUMN,
    BindingRef,
    KeyHit,
    MatchedTerm,
    MatchKind,
    binding_spec,
    column_keys,
    group_matches,
    unique_bindings,
)
from dc_odcs.terms import MAX_TERM_BINDINGS, MAX_TERM_MAJOR
from pydantic import ValidationError

pytestmark = pytest.mark.unit

FOLDER = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"


def _id(n: int) -> uuid.UUID:
    return uuid.UUID(int=n)


def hit(
    key: str, n: int, *, state: str = "approved", kind: MatchKind = "name", name: str = ""
) -> KeyHit:
    name = name or f"Term {n}"
    return KeyHit(
        key=key,
        name_key=term_key(name),
        term=MatchedTerm(
            term_id=_id(n),
            name=name,
            state=state,
            major=1,
            matched_on=kind,
            meaning_preview="A meaning.",
            logical_type="string",
            classification="internal",
        ),
    )


def test_column_keys_group_names_by_the_stored_key_and_skip_empty_keys() -> None:
    keys = column_keys(["cust_id", "Customer ID", "___", "customerId", "Customer ID"])
    assert keys == {"customer id": ["Customer ID", "customerId"], "cust id": ["cust_id"]}


def test_ranking_is_approved_first_then_kind_then_name_then_id() -> None:
    columns = ["customer_id"]
    keys = column_keys(columns)
    key = "customer id"
    hits = [
        hit(key, 1, state="proposed", kind="name", name="Alpha"),
        hit(key, 2, kind="abbreviation", name="Alpha"),
        hit(key, 3, kind="synonym", name="Zulu"),
        hit(key, 4, kind="synonym", name="Bravo"),
        hit(key, 6, kind="name", name="Same"),
        hit(key, 5, kind="name", name="Same"),
    ]
    [match] = group_matches(columns, keys, hits)
    assert match.column == "customer_id"
    assert [term.term_id for term in match.terms] == [_id(5), _id(6), _id(4), _id(3), _id(2)]
    assert match.more is True


def test_a_term_reached_by_two_key_rows_appears_once_with_its_best_kind() -> None:
    columns = ["Customer"]
    keys = column_keys(columns)
    hits = [
        hit("customer", 1, kind="abbreviation"),
        hit("customer", 1, kind="name"),
        hit("customer", 2, kind="synonym"),
    ]
    [match] = group_matches(columns, keys, hits)
    assert [(term.term_id, term.matched_on) for term in match.terms] == [
        (_id(1), "name"),
        (_id(2), "synonym"),
    ]
    assert match.more is False


def test_at_most_five_terms_per_column_and_more_only_past_five() -> None:
    columns = ["account code"]
    keys = column_keys(columns)
    exactly = [hit("account code", n) for n in range(MAX_TERMS_PER_COLUMN)]
    [match] = group_matches(columns, keys, exactly)
    assert len(match.terms) == MAX_TERMS_PER_COLUMN
    assert match.more is False
    [over] = group_matches(columns, keys, [*exactly, hit("account code", 99)])
    assert len(over.terms) == MAX_TERMS_PER_COLUMN
    assert over.more is True


def test_columns_keep_their_order_share_a_key_and_drop_when_unmatched() -> None:
    columns = ["Customer ID", "unrelated", "customerId", "---", "Customer ID"]
    keys = column_keys(columns)
    found = group_matches(columns, keys, [hit("customer id", 1), hit("other", 2)])
    assert [match.column for match in found] == ["Customer ID", "customerId"]
    assert all(match.terms[0].term_id == _id(1) for match in found)


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"folder_id": FOLDER, "columns": ["customer_id"]}
    body.update(overrides)
    return body


def test_the_request_accepts_the_caps_exactly() -> None:
    names = ["c" * MAX_MATCH_COLUMN_CHARS] * MAX_MATCH_COLUMNS
    parsed = GlossaryTermMatchesIn.model_validate(_body(columns=names))
    assert len(parsed.columns) == MAX_MATCH_COLUMNS
    assert GlossaryTermMatchesIn.model_validate({"folder_id": FOLDER}).columns == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"columns": ["c"] * (MAX_MATCH_COLUMNS + 1)},
        {"columns": ["c" * (MAX_MATCH_COLUMN_CHARS + 1)]},
        {"columns": [""]},
        {"columns": ["a\x00b"]},
        {"columns": ["a\nb"]},
        {"columns": ["a\x7fb"]},
        {"columns": [1]},
        {"folder_id": "nope"},
        {"unknown": True},
    ],
)
def test_the_request_refuses_more_than_the_caps_and_unknown_keys(overrides: dict[str, Any]) -> None:
    body = _body(**overrides)
    with pytest.raises(ValidationError):
        GlossaryTermMatchesIn.model_validate(body)


def _binding(n: int = 1, major: Any = 1) -> dict[str, Any]:
    return {"term_id": str(_id(n)), "major": major}


def test_the_request_accepts_the_binding_caps_exactly() -> None:
    bindings = [_binding(n) for n in range(MAX_TERM_BINDINGS)]
    parsed = GlossaryTermMatchesIn.model_validate(_body(bindings=bindings))
    assert len(parsed.bindings) == MAX_TERM_BINDINGS
    top = GlossaryTermMatchesIn.model_validate(_body(bindings=[_binding(major=MAX_TERM_MAJOR)]))
    assert top.bindings[0].major == MAX_TERM_MAJOR
    assert GlossaryTermMatchesIn.model_validate(_body()).bindings == []


@pytest.mark.parametrize(
    "bindings",
    [
        [_binding(n) for n in range(MAX_TERM_BINDINGS + 1)],
        [_binding(major=0)],
        [_binding(major=MAX_TERM_MAJOR + 1)],
        [_binding(major=True)],
        [_binding(major="1")],
        [_binding(major=1.5)],
        [{"term_id": "nope", "major": 1}],
        [{**_binding(), "minor": 0}],
        [{"major": 1}],
    ],
)
def test_the_request_refuses_bad_bindings(bindings: list[Any]) -> None:
    body = _body(bindings=bindings)
    with pytest.raises(ValidationError):
        GlossaryTermMatchesIn.model_validate(body)


def test_duplicate_bindings_are_answered_once_in_order() -> None:
    refs = [
        BindingRef(_id(2), 1),
        BindingRef(_id(1), 1),
        BindingRef(_id(2), 1),
        BindingRef(_id(2), 2),
    ]
    assert unique_bindings(refs) == [
        BindingRef(_id(2), 1),
        BindingRef(_id(1), 1),
        BindingRef(_id(2), 2),
    ]


def _term(state: str = "approved") -> GlossaryTerm:
    return GlossaryTerm(id=_id(7), name="Customer ID", state=state, folder_id=_id(70))


def _version(major: int = 1, minor: int = 1, state: str = "approved") -> GlossaryTermVersion:
    return GlossaryTermVersion(
        term_id=_id(7),
        major=major,
        minor=minor,
        state=state,
        name="Customer ID",
        meaning="The id of a customer.",
        logical_type="string",
        format="uuid",
        classification="internal",
        allowed_values=["a", "b"],
        unit=None,
    )


def test_an_unknown_or_hidden_term_and_an_unapproved_major_say_only_not_available() -> None:
    ref = BindingRef(_id(7), 3)
    for spec in (
        binding_spec(ref, None, None, in_chain=False),
        binding_spec(ref, None, None, in_chain=True),
        binding_spec(ref, _term(), None, in_chain=True),
    ):
        assert spec.status == "not_available"
        assert (spec.term_id, spec.major) == (_id(7), 3)
        assert spec.name is None
        assert spec.state is None
        assert spec.version is None
        assert spec.meaning is None
        assert spec.allowed_values is None


def test_a_visible_term_outside_the_chain_names_itself_only() -> None:
    spec = binding_spec(BindingRef(_id(7), 1), _term(), _version(), in_chain=False)
    assert spec.status == "outside_chain"
    assert spec.name == "Customer ID"
    assert spec.state is None
    assert spec.version is None
    assert spec.meaning is None
    assert spec.logical_type is None
    assert spec.classification is None


@pytest.mark.parametrize(
    ("term_state", "version_state", "minor", "version"),
    [
        ("approved", "approved", 1, "1.1"),
        ("approved", "superseded", 4, "1.4"),
        ("deprecated", "approved", 0, "1.0"),
        ("proposed", "proposed", 0, "1.0"),
    ],
)
def test_a_resolved_binding_carries_the_pinned_spec(
    term_state: str, version_state: str, minor: int, version: str
) -> None:
    spec = binding_spec(
        BindingRef(_id(7), 1),
        _term(term_state),
        _version(minor=minor, state=version_state),
        in_chain=True,
    )
    assert spec.status == "resolved"
    assert spec.state == term_state
    assert spec.version == version
    assert (spec.name, spec.meaning) == ("Customer ID", "The id of a customer.")
    assert (spec.logical_type, spec.format, spec.classification) == ("string", "uuid", "internal")
    assert spec.allowed_values == ("a", "b")
    assert spec.unit is None


def test_a_column_name_that_expands_beyond_a_key_matches_nothing_instead_of_failing() -> None:
    long_name = "ﷺ" * 400
    keys = column_keys([long_name, "customer_id"])
    assert list(keys) == ["customer id"]
    assert group_matches([long_name], keys, []) == []
