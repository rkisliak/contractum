"""GLOS-05, GLOS-06: the one term-name normaliser and the A-Z initial (T-20-07, T-20-08).

Examples pin the spellings that must collide and the trivial plural rule; Hypothesis proves the
key is idempotent, made of casefolded word characters and single spaces, blind to case and to the
choice of separator, bounded, and never raises on text within the input cap.
"""

from __future__ import annotations

import unicodedata

import pytest
from dc_odcs.terms import MAX_NAME_INPUT_CHARS, MAX_NAME_KEY_CHARS, name_initial, normalise_name
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytestmark = pytest.mark.unit

_CASE = settings(max_examples=500, deadline=None, suppress_health_check=[HealthCheck.too_slow])
_SEPARATORS = (" ", "_", "-", ".", "/", ":", "  ", "\t")
# Words of ASCII letters, digits and casings, joined by a separator: the shapes real column and
# term names take, so the separator and case properties meet camelCase and digit runs too.
_WORD = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    min_size=1,
    max_size=8,
)


@pytest.mark.parametrize(
    "spelling",
    [
        "Customer ID",
        "customer_id",
        "customerId",
        "CustomerID",
        "CUSTOMER-ID",
        "customer-id",
        "customer.id",
        "  Customer   ID ",
        "Ｃｕｓｔｏｍｅｒ ＩＤ",
        "customer__id",
        "customer/id",
    ],
)
def test_spellings_of_one_name_collide(spelling: str) -> None:
    assert normalise_name(spelling) == "customer id"


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("HTTPServerError", "http server error"),
        ("order2Line", "order 2 line"),
        ("Orders", "order"),
        ("Addresses", "address"),
        ("Categories", "category"),
        ("Status", "status"),
        ("Class", "class"),
        ("Analysis", "analysis"),
        ("ids", "ids"),
        ("URLs", "url"),
        ("CustomerIDsCount", "customer ids count"),
        ("AString", "a string"),
        ("total orders", "total order"),
        ("orders total", "orders total"),
        ("Straße", "strasse"),
        ("Émission", "émission"),
        ("ﬁle", "file"),
        ("x²", "x 2"),
    ],
)
def test_split_casefold_and_plural(text: str, key: str) -> None:
    assert normalise_name(text) == key


@pytest.mark.parametrize("text", ["", " ", "___", " - . ", "\t\n", "!?"])
def test_empty_and_separator_only_input_give_empty_key(text: str) -> None:
    assert normalise_name(text) == ""


def test_input_above_the_cap_is_refused_before_any_work() -> None:
    assert len(normalise_name("a" * MAX_NAME_INPUT_CHARS)) == MAX_NAME_INPUT_CHARS
    with pytest.raises(ValueError, match="name too long"):
        normalise_name("a" * (MAX_NAME_INPUT_CHARS + 1))


def test_a_key_that_expands_past_the_output_cap_is_refused() -> None:
    # U+FDFA expands to 18 characters under NFKC: within the input cap, past the output cap.
    with pytest.raises(ValueError, match="name too long"):
        normalise_name("ﷺ" * MAX_NAME_INPUT_CHARS)


@_CASE
@given(st.text(max_size=200))
def test_normalise_is_idempotent(text: str) -> None:
    key = normalise_name(text)
    assert normalise_name(key) == key


@_CASE
@given(st.text(max_size=200))
def test_key_is_casefolded_words_and_single_spaces(text: str) -> None:
    key = normalise_name(text)
    assert len(key) <= MAX_NAME_KEY_CHARS
    assert key == key.strip()
    assert "  " not in key
    for token in key.split(" ") if key else []:
        assert token
        assert token == unicodedata.normalize("NFKC", token.casefold())
        assert all(unicodedata.category(ch)[0] in "LMN" for ch in token)


@_CASE
@given(st.lists(_WORD, min_size=1, max_size=6), st.data())
def test_case_and_separator_changes_never_change_the_key(
    words: list[str], data: st.DataObject
) -> None:
    separators = [data.draw(st.sampled_from(_SEPARATORS)) for _ in words[1:]]
    other = [data.draw(st.sampled_from(_SEPARATORS)) for _ in words[1:]]
    text = words[0] + "".join(sep + word for sep, word in zip(separators, words[1:], strict=True))
    swapped = words[0] + "".join(sep + word for sep, word in zip(other, words[1:], strict=True))
    assert normalise_name(text) == normalise_name(swapped)
    assert normalise_name(text.upper()) == normalise_name(text.lower())


@_CASE
@given(st.text(max_size=MAX_NAME_INPUT_CHARS))
def test_never_raises_within_the_input_cap_short_of_expansion(text: str) -> None:
    if len(unicodedata.normalize("NFKC", text)) <= MAX_NAME_INPUT_CHARS:
        assert isinstance(normalise_name(text), str)


@pytest.mark.parametrize(
    ("text", "initial"),
    [
        ("Émission", "E"),
        ("customer", "C"),
        ("Customer", "C"),
        ("1st party", "#"),
        ("", "#"),
        ("   ", "#"),
        ("  zone", "Z"),
        ("Ｚone", "Z"),
        ("ﬁle", "F"),
        ("_id", "#"),
        ("Øre", "#"),
        ("Ωmega", "#"),
        ("ßeta", "S"),
    ],
)
def test_name_initial(text: str, initial: str) -> None:
    assert name_initial(text) == initial


@_CASE
@given(st.text(max_size=200))
def test_name_initial_is_one_letter_or_hash(text: str) -> None:
    initial = name_initial(text)
    assert initial == "#" or (len(initial) == 1 and "A" <= initial <= "Z")
