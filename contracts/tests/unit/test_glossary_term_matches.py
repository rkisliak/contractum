"""The column look-alike match and its request caps, without a database."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from dc_contracts.api.glossary import GlossaryTermMatchesIn
from dc_contracts.glossary.keys import term_key
from dc_contracts.glossary.term_matches import (
    MAX_MATCH_COLUMN_CHARS,
    MAX_MATCH_COLUMNS,
    MAX_TERMS_PER_COLUMN,
    KeyHit,
    MatchedTerm,
    column_keys,
    group_matches,
)
from pydantic import ValidationError

pytestmark = pytest.mark.unit

FOLDER = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"


def _id(n: int) -> uuid.UUID:
    return uuid.UUID(int=n)


def hit(key: str, n: int, *, state: str = "approved", kind: str = "name", name: str = "") -> KeyHit:
    name = name or f"Term {n}"
    return KeyHit(
        key=key,
        name_key=term_key(name),
        term=MatchedTerm(
            term_id=_id(n),
            name=name,
            state=state,
            major=1,
            matched_on=kind,  # type: ignore[arg-type]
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
    assert len(match.terms) == MAX_TERMS_PER_COLUMN and match.more is False
    [over] = group_matches(columns, keys, [*exactly, hit("account code", 99)])
    assert len(over.terms) == MAX_TERMS_PER_COLUMN and over.more is True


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
    with pytest.raises(ValidationError):
        GlossaryTermMatchesIn.model_validate(_body(**overrides))
