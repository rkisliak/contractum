"""GLOS-10, D-19: the built-in abbreviation list and the bounded two-way expansion (T-20-07)."""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import Any, cast

import pytest
from dc_odcs.terms import (
    BUILTIN_ABBREVIATIONS,
    MAX_VARIANTS,
    abbreviation_variants,
    normalise_name,
)
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytestmark = pytest.mark.unit

_CASE = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])

# UI-SPEC "Abbreviations": the initial built-in list.
_UI_SPEC_LIST = {
    "acct": "account",
    "addr": "address",
    "amt": "amount",
    "avg": "average",
    "bal": "balance",
    "cat": "category",
    "cnt": "count",
    "cust": "customer",
    "desc": "description",
    "dt": "date",
    "emp": "employee",
    "id": "identifier",
    "inv": "invoice",
    "mgr": "manager",
    "nbr": "number",
    "num": "number",
    "ord": "order",
    "pct": "percent",
    "prod": "product",
    "qty": "quantity",
    "ref": "reference",
    "seq": "sequence",
    "src": "source",
    "tgt": "target",
    "ts": "timestamp",
    "txn": "transaction",
    "usr": "user",
}
_SHORT_FORM = re.compile(r"^[a-z0-9]{1,12}$")
_KEY_WORDS = sorted({*BUILTIN_ABBREVIATIONS, *BUILTIN_ABBREVIATIONS.values(), "total", "line"})


def test_builtin_list_is_the_ui_spec_list_and_read_only() -> None:
    assert isinstance(BUILTIN_ABBREVIATIONS, MappingProxyType)
    assert dict(BUILTIN_ABBREVIATIONS) == _UI_SPEC_LIST
    assert len(BUILTIN_ABBREVIATIONS) == 27
    with pytest.raises(TypeError):
        cast(Any, BUILTIN_ABBREVIATIONS)["xyz"] = "anything"


@pytest.mark.parametrize(("short", "word"), sorted(_UI_SPEC_LIST.items()))
def test_builtin_entries_are_normalised(short: str, word: str) -> None:
    assert _SHORT_FORM.match(short)
    assert normalise_name(short) == short
    assert normalise_name(word) == word


def test_expansion_and_contraction_both_ways() -> None:
    forward = abbreviation_variants("cust id", BUILTIN_ABBREVIATIONS)
    assert {"customer id", "customer identifier", "cust identifier"} <= forward
    backward = abbreviation_variants("customer identifier", BUILTIN_ABBREVIATIONS)
    assert {"cust id", "cust identifier", "customer id"} <= backward


def test_several_short_forms_for_one_word() -> None:
    assert abbreviation_variants("num", BUILTIN_ABBREVIATIONS) == {"number", "nbr"}
    assert abbreviation_variants("nbr", BUILTIN_ABBREVIATIONS) == {"number", "num"}
    assert abbreviation_variants("number", BUILTIN_ABBREVIATIONS) == {"nbr", "num"}
    assert "order nbr" in abbreviation_variants("ord num", BUILTIN_ABBREVIATIONS)


def test_a_key_with_no_known_word_has_no_variant() -> None:
    assert abbreviation_variants("total line", BUILTIN_ABBREVIATIONS) == frozenset()
    assert abbreviation_variants("", BUILTIN_ABBREVIATIONS) == frozenset()


def test_only_the_given_mapping_is_used() -> None:
    assert abbreviation_variants("cust id", {}) == frozenset()
    assert abbreviation_variants("cust id", {"foo": "bar"}) == frozenset()
    organization = {**BUILTIN_ABBREVIATIONS, "po": "purchase order", "lne": "line"}
    assert abbreviation_variants("po lne", organization) == {
        "purchase order lne",
        "po line",
        "purchase order line",
    }
    # A multi-word expansion is never contracted: key words have no space.
    assert "po" not in abbreviation_variants("purchase order", organization)


def test_variants_are_capped() -> None:
    key = " ".join(["number"] * 10)
    variants = abbreviation_variants(key, BUILTIN_ABBREVIATIONS)
    assert len(variants) == MAX_VARIANTS
    assert key not in variants
    assert variants == abbreviation_variants(key, BUILTIN_ABBREVIATIONS)


@_CASE
@given(st.lists(st.sampled_from(_KEY_WORDS), max_size=8))
def test_variants_are_bounded_deterministic_and_exclude_the_key(words: list[str]) -> None:
    key = " ".join(words)
    variants = abbreviation_variants(key, BUILTIN_ABBREVIATIONS)
    assert key not in variants
    assert len(variants) <= MAX_VARIANTS
    assert variants == abbreviation_variants(key, dict(BUILTIN_ABBREVIATIONS))
    for variant in variants:
        assert len(variant.split(" ")) == len(words)
