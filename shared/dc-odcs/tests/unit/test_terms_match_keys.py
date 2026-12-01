"""Matching keys and the opt-out marker of the mandatory-binding switch (MAND-01, MAND-04).

A column matches a glossary term only by the exact key of its name, a generic name (``id``,
``name``, ``status``, ``code``) only in its object-qualified form. The "intentionally not bound"
marker is a plain ODCS ``customProperties`` entry, valid on both vendored schemas.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from dc_odcs import (
    MAX_MATCH_KEY_CHARS,
    OPT_OUT_PROPERTY,
    OPT_OUT_VALUE,
    RESERVED_COLUMN_KEYS,
    ColumnMatchKey,
    column_match_keys,
    is_opted_out,
    iter_properties,
    load_yaml,
    match_key,
    validate_structure,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
MARKER = {
    "property": OPT_OUT_PROPERTY,
    "value": OPT_OUT_VALUE,
    "description": "A technical surrogate key with no business meaning.",
}


def doc(*schema: dict[str, Any]) -> dict[str, Any]:
    return {"schema": list(schema)}


def test_a_plain_column_yields_its_own_key() -> None:
    document = doc({"name": "orders", "properties": [{"name": "customer_id"}]})
    assert column_match_keys(document) == [
        ColumnMatchKey("/schema/0/properties/0", "customer id", False)
    ]


@pytest.mark.parametrize("name", ["id", "ID", "Name", "STATUS", "code", "codes"])
def test_a_reserved_column_yields_only_the_qualified_key(name: str) -> None:
    document = doc({"name": "customer", "properties": [{"name": name}]})
    [found] = column_match_keys(document)
    assert found.qualified is True
    assert found.key == match_key(f"customer {name}")
    assert found.key.startswith("customer ")


def test_a_nested_reserved_column_is_qualified_by_its_parent_property() -> None:
    document = doc(
        {
            "name": "orders",
            "properties": [
                {"name": "shipment", "properties": [{"name": "status"}]},
                {"name": "lines", "items": {"properties": [{"name": "code"}]}},
            ],
        }
    )
    keys = column_match_keys(document)
    assert ColumnMatchKey("/schema/0/properties/0/properties/0", "shipment status", True) in keys
    assert ColumnMatchKey("/schema/0/properties/1/items/properties/0", "line code", True) in keys
    # the parents themselves are plain columns
    assert ColumnMatchKey("/schema/0/properties/0", "shipment", False) in keys


@pytest.mark.parametrize(
    ("owner", "key"),
    [
        ("orders", "order id"),
        ("Orders", "order id"),
        ("order", "order id"),
        ("categories", "category id"),
        ("addresses", "address id"),
        ("customer_orders", "customer order id"),
        ("CustomerOrders", "customer order id"),
        ("status", "status id"),
        ("bus", "bus id"),
    ],
)
def test_the_owner_of_a_reserved_column_is_singularised(owner: str, key: str) -> None:
    # The object name is keyed on its own first, so "orders" matches a term named "Order ID".
    document = doc({"name": owner, "properties": [{"name": "id"}]})
    assert column_match_keys(document) == [ColumnMatchKey("/schema/0/properties/0", key, True)]


def test_an_id_in_a_plural_object_matches_the_singular_term_name() -> None:
    document = doc({"name": "orders", "properties": [{"name": "id"}]})
    [found] = column_match_keys(document)
    assert found.key == match_key("Order ID")


def test_the_qualified_key_is_stable_under_renormalising() -> None:
    document = doc({"name": "Orders", "properties": [{"name": "ID"}, {"name": "Status"}]})
    first = column_match_keys(document)
    assert first == column_match_keys(copy.deepcopy(document))
    assert all(match_key(found.key) == found.key for found in first)


def test_a_reserved_column_whose_owner_has_no_key_yields_nothing() -> None:
    document = doc({"name": "o" * 600, "properties": [{"name": "id"}]})
    assert column_match_keys(document) == []


def test_a_reserved_column_without_an_owner_yields_nothing() -> None:
    assert column_match_keys(doc({"properties": [{"name": "id"}]})) == []


def test_properties_without_a_usable_name_yield_nothing() -> None:
    document = doc(
        {
            "name": "t",
            "properties": [
                {"logicalType": "string"},
                {"name": ""},
                {"name": 7},
                {"name": "x" * 600},
            ],
        }
    )
    assert column_match_keys(document) == []


def test_keys_are_in_document_order_and_follow_iter_properties() -> None:
    document = doc(
        {"name": "a", "properties": [{"name": "first", "properties": [{"name": "inner"}]}]},
        {"name": "b", "properties": [{"name": "second"}]},
    )
    pointers = [found.pointer for found in column_match_keys(document)]
    assert pointers == [pointer for pointer, _ in iter_properties(document)]


def test_keys_are_cut_like_the_stored_term_keys() -> None:
    name = "word " * 100  # 500 characters, under the input cap
    found = column_match_keys(doc({"name": "t", "properties": [{"name": name}]}))
    assert len(found[0].key) <= MAX_MATCH_KEY_CHARS
    assert found[0].key == match_key(name)
    assert match_key("x" * 600) == ""


def test_the_reserved_set_is_exactly_the_four_generic_names() -> None:
    assert frozenset({"id", "name", "status", "code"}) == RESERVED_COLUMN_KEYS


def test_is_opted_out_needs_the_exact_marker() -> None:
    assert is_opted_out({"customProperties": [MARKER]})
    assert is_opted_out({"customProperties": [{"property": "unit", "value": "cm"}, MARKER]})
    assert not is_opted_out({"customProperties": [{"property": OPT_OUT_PROPERTY, "value": "yes"}]})
    assert not is_opted_out(
        {"customProperties": [{"property": "glossarybinding", "value": OPT_OUT_VALUE}]}
    )
    assert not is_opted_out({"customProperties": {"property": OPT_OUT_PROPERTY}})
    assert not is_opted_out({"customProperties": ["x"]})
    assert not is_opted_out({})
    assert not is_opted_out("not a property")


def _mark_first_unbound(document: dict[str, Any]) -> dict[str, Any]:
    marked = copy.deepcopy(document)
    for _pointer, prop in iter_properties(marked):
        if "authoritativeDefinitions" not in prop:
            prop.setdefault("customProperties", []).append(dict(MARKER))
            return marked
    raise AssertionError("the fixture has no unbound column")


@pytest.mark.parametrize(
    ("fixture", "api_version"),
    [("bound-v3.1.0.json", "v3.1.0"), ("bound-v3.2.0.yaml", "v3.2.0")],
)
def test_the_marker_is_valid_odcs(fixture: str, api_version: str) -> None:
    text = (FIXTURES / fixture).read_text(encoding="utf-8")
    document = json.loads(text) if fixture.endswith(".json") else load_yaml(text)
    marked = _mark_first_unbound(document)
    report = validate_structure(marked, api_version)
    assert report.valid, report.errors
    assert any(is_opted_out(prop) for _pointer, prop in iter_properties(marked))
