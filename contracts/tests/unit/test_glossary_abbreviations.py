"""Abbreviation list inputs without a database: the stored word, the request body and the cursor.

The word a short form stands for is normalised like a term name and must be one word; the body
refuses anything else with a field error that never repeats the value; the list cursor is strict
(one position, one spelling, no other list's cursor).
"""

from __future__ import annotations

import base64
import uuid

import pytest
from dc_contracts.api.glossary import GlossaryAbbreviationIn
from dc_contracts.glossary.abbreviations import (
    EXPANSION_MAX_CHARS,
    decode_cursor,
    encode_cursor,
    normalise_expansion,
)
from dc_core.problems import ProblemError
from pydantic import ValidationError

pytestmark = pytest.mark.unit

ORG = uuid.UUID("019b2c4d-0000-7000-8000-000000000001")


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("remittance", "remittance"),
        ("Settlements", "settlement"),
        ("ＡＭＯＵＮＴ", "amount"),
        ("2", "2"),
    ],
)
def test_the_word_is_stored_normalised(text: str, word: str) -> None:
    assert normalise_expansion(text) == word


@pytest.mark.parametrize(
    "text", ["two words", "pay2", "--", "", "a_b", "x" * (EXPANSION_MAX_CHARS + 1)]
)
def test_the_word_must_be_one_word_of_letters_or_digits(text: str) -> None:
    with pytest.raises(ValueError, match="one word"):
        normalise_expansion(text)


def test_the_body_normalises_the_word_and_refuses_bad_values() -> None:
    body = GlossaryAbbreviationIn.model_validate({"abbr": "stl", "expansion": "Settlements"})
    assert (body.abbr, body.expansion) == ("stl", "settlement")
    for bad in (
        {"abbr": "STL", "expansion": "settlement"},
        {"abbr": "a" * 13, "expansion": "settlement"},
        {"abbr": "stl", "expansion": "STL"},  # the same word as the short form once normalised
        {"abbr": "stl", "expansion": "settlement", "note": "x"},
    ):
        with pytest.raises(ValidationError):
            GlossaryAbbreviationIn.model_validate(bad)


@pytest.mark.parametrize("position", [("cust", uuid.UUID(int=0)), ("rmt", ORG), ("a1", ORG)])
def test_the_cursor_round_trips(position: tuple[str, uuid.UUID]) -> None:
    raw = encode_cursor(*position)
    assert "=" not in raw
    assert decode_cursor(raw) == position


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "!!",
        _b64(f"n:cust:{ORG}"),  # another list's cursor
        _b64(f"b:CUST:{ORG}"),
        _b64(f"b:cust:{str(ORG).upper()}"),
        _b64(f"b:cust:{ORG.hex}"),
        _b64("b:cust"),
        _b64(f"b:toolongabbrev:{ORG}"),
        encode_cursor("cust", ORG) + "=",
        "A" * 129,
    ],
)
def test_a_changed_cursor_is_a_422(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        decode_cursor(raw)
    assert caught.value.status == 422
