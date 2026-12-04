"""The glossary list cursors, the key builder and the list schema, without a database.

Both cursors are strict: one position has exactly one cursor, anything else (another encoding,
padding, a stray character, the other order's cursor, a key out of bounds) is a 422 at
``/query/cursor``. The key builder yields the name, the synonyms and their abbreviation spellings.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Callable
from datetime import date
from typing import get_args

import pytest
from dc_contracts.api.glossary import GlossaryStateFilter, GlossaryTermListOut
from dc_contracts.glossary.keys import MAX_KEY_CHARS, build_term_keys
from dc_contracts.glossary.models import TERM_STATES, GlossaryTermVersion
from dc_contracts.glossary.search import (
    MAX_LETTERS,
    STATE_FILTERS,
    decode_name_cursor,
    decode_rank_cursor,
    encode_name_cursor,
    encode_rank_cursor,
    is_overdue,
)
from dc_core.problems import ProblemError
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.unit

TERM = uuid.UUID("019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa")
# Keys as the database cuts them: up to 128 characters, never NUL.
keys = st.text(
    st.characters(blacklist_characters="\x00", blacklist_categories=("Cs",)), max_size=128
)


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode("ascii").rstrip("=")


def assert_invalid(decode: Callable[[str], object], raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        decode(raw)
    problem = caught.value
    assert problem.status == 422
    assert problem.extensions["errors"] == [
        {"pointer": "/query/cursor", "detail": "cursor is not valid"}
    ]


@given(key=keys, term_id=st.uuids())
def test_a_name_cursor_round_trips(key: str, term_id: uuid.UUID) -> None:
    raw = encode_name_cursor(key, term_id)
    assert decode_name_cursor(raw) == (key, term_id)
    assert "=" not in raw


@given(bucket=st.integers(0, 999_999), key=keys, term_id=st.uuids())
def test_a_rank_cursor_round_trips(bucket: int, key: str, term_id: uuid.UUID) -> None:
    raw = encode_rank_cursor(bucket, key, term_id)
    assert decode_rank_cursor(raw) == (bucket, key, term_id)


def test_each_order_refuses_the_other_orders_cursor() -> None:
    assert_invalid(decode_rank_cursor, encode_name_cursor("customer id", TERM))
    assert_invalid(decode_name_cursor, encode_rank_cursor(900, "customer id", TERM))


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not base64!",
        b64("n:"),
        b64(f"n:{TERM}"),  # no key separator
        b64(f"x:{TERM}:key"),  # unknown prefix
        b64(f"n:{str(TERM).upper()}:key"),  # not the canonical uuid spelling
        b64(f"n:{TERM.hex}:key"),  # uuid without dashes
        b64(f"n:{TERM}:" + "k" * 129),  # key above the 128 characters of the sort key
        b64(f"n:{TERM}:a\x00b"),  # NUL cannot be bound
        b64(f"n:{TERM}:key") + "==",  # padding is not canonical
        b64(f"n:{TERM}:key") + "\n",
        base64.b64encode(f"n:{TERM}:key?>".encode()).decode(),  # standard alphabet
        "A" * 1025,  # longer than any valid cursor
        base64.urlsafe_b64encode(b"n:\xff\xfe").decode().rstrip("="),  # not UTF-8
    ],
)
def test_malformed_name_cursors_are_422(raw: str) -> None:
    assert_invalid(decode_name_cursor, raw)


@pytest.mark.parametrize(
    "raw",
    [
        b64(f"r:{TERM}:key"),  # no bucket
        b64(f"r::{TERM}:key"),
        b64(f"r:01:{TERM}:key"),  # leading zero: not the canonical number
        b64(f"r:-1:{TERM}:key"),
        b64(f"r:+5:{TERM}:key"),
        b64(f"r: 5:{TERM}:key"),
        b64(f"r:1000000:{TERM}:key"),  # above the largest bucket
        b64(f"r:5.0:{TERM}:key"),
        b64(f"r:5:{TERM}"),
        b64(f"r:5:{TERM}:" + "k" * 129),
        b64(f"r:5:{TERM}:a\x00"),
        b64(f"r:5:{TERM}:key") + "=",
    ],
)
def test_malformed_rank_cursors_are_422(raw: str) -> None:
    assert_invalid(decode_rank_cursor, raw)


def test_the_list_answer_has_no_total_or_count() -> None:
    assert set(GlossaryTermListOut.model_fields) == {"items", "next_cursor", "letters"}
    # A to Z plus "#".
    assert MAX_LETTERS == 27


def test_the_state_filter_lists_every_term_state_and_any() -> None:
    assert get_args(GlossaryStateFilter) == STATE_FILTERS == (*TERM_STATES, "any")


def test_overdue_means_a_review_date_before_today() -> None:
    today = date(2026, 12, 1)
    assert is_overdue(date(2026, 11, 30), today)
    assert not is_overdue(today, today)
    assert not is_overdue(None, today)


def version(name: str, synonyms: list[str]) -> GlossaryTermVersion:
    return GlossaryTermVersion(id=uuid.uuid4(), term_id=TERM, name=name, synonyms=synonyms)


def test_keys_hold_the_name_the_synonyms_and_their_abbreviation_spellings() -> None:
    org = uuid.uuid4()
    rows = build_term_keys(
        version("Customer ID", ["Client", "customer_id"]), {}, organization_id=org
    )
    by_key = {row.key: (row.kind, row.display) for row in rows}
    assert by_key["customer id"] == ("name", "Customer ID")
    assert by_key["client"] == ("synonym", "Client")
    # "customer_id" normalises to the name's key, so it is not repeated as a synonym.
    assert sum(1 for row in rows if row.key == "customer id") == 1
    for variant in ("cust id", "customer identifier", "cust identifier"):
        assert by_key[variant] == ("abbreviation", variant)
    assert {row.term_id for row in rows} == {TERM}
    assert {row.organization_id for row in rows} == {org}
    assert len(by_key) == len(rows)


def test_an_organization_list_adds_and_overrides_short_forms() -> None:
    rows = build_term_keys(
        version("Purchase Order", []),
        {"po": "purchase order", "ord": "ordinal"},
        organization_id=None,
    )
    keys_found = {row.key for row in rows}
    # "ord" now stands for "ordinal", so it is no short form of "order" any more.
    assert "purchase ord" not in keys_found
    assert "purchase order" in keys_found


def test_a_key_never_outgrows_the_index() -> None:
    # U+FDFA expands to 18 characters under NFKC: 120 of them would give a key of about 2280.
    rows = build_term_keys(version("\ufdfa" * 120, ["--"]), {}, organization_id=None)
    assert rows
    assert all(0 < len(row.key) <= MAX_KEY_CHARS for row in rows)
    assert all(row.key == row.key.strip() for row in rows)
    # A synonym with no letter or number has no key.
    assert [row.kind for row in rows] == ["name"]
