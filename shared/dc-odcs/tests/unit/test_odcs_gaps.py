"""Edges of the term helpers and the binding diff that the main suites leave out."""

from __future__ import annotations

from typing import Any

import pytest
from dc_odcs import column_match_keys
from dc_odcs.diff import compare
from dc_odcs.diff.bindings import binding_changes
from dc_odcs.terms import name_initial

pytestmark = pytest.mark.unit

TERM = "0b5f0f8e-5d0e-4b7a-9c1e-1a2b3c4d5e6f"
URL = f"https://contractum/api/v1/glossary/terms/{TERM}/versions/1"


def test_a_name_that_starts_with_a_lone_combining_mark_has_the_hash_initial() -> None:
    assert name_initial("́accent") == "#"
    assert name_initial("Émission") == "E"


def test_a_reserved_column_whose_qualified_name_is_too_long_to_key_yields_nothing() -> None:
    owner = "a" * 200
    too_long = "id" + "_" * 400  # the key is still ``id``, but ``<owner> <name>`` passes 512 chars
    document = {"schema": [{"name": owner, "properties": [{"name": too_long}, {"name": "id"}]}]}
    keys = column_match_keys(document)
    assert [(key.pointer, key.key, key.qualified) for key in keys] == [
        ("/schema/0/properties/1", f"{owner} id", True)
    ]


def contract(*properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": "orders-contract",
        "version": "1.0.0",
        "schema": [{"name": "orders", "properties": list(properties)}],
    }


def test_a_binding_on_a_property_without_a_name_is_not_diffed() -> None:
    nameless = {
        "logicalType": "string",
        "authoritativeDefinitions": [{"type": "glossary", "url": URL}],
    }
    before = contract({"name": "id", "logicalType": "string"}, nameless)
    after = contract({"name": "id", "logicalType": "string"})
    assert binding_changes(before, after) == []
    assert not [c for c in compare(before, after).changes if c.code.startswith("term-")]
