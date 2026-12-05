"""BIND-04: a change of meaning is classified like what it is (Phase 22, D-R5).

Linking a column to another glossary term or moving its pin to another major is breaking,
dropping a link is a warning and adding one is info. Properties are paired by the walk's
name-keyed path; the URL host never matters, only the term id and the major.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from dc_odcs.diff import CLASSIFIER_VERSION, compare, required_bump
from dc_odcs.diff.bindings import BINDING_CODES, binding_changes
from dc_odcs.diff.model import Change, value_allowed

pytestmark = pytest.mark.unit

TERM_A = "0b5f0f8e-5d0e-4b7a-9c1e-1a2b3c4d5e6f"
TERM_B = "7d1c2a3b-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
BINDING_ROWS = frozenset(BINDING_CODES)


def url(term: str, major: int, host: str = "https://contractum") -> str:
    return f"{host}/api/v1/glossary/terms/{term}/versions/{major}"


def prop(name: str, *urls: str, **extra: Any) -> dict[str, Any]:
    node: dict[str, Any] = {"name": name, "logicalType": "string", **extra}
    if urls:
        node["authoritativeDefinitions"] = [{"type": "glossary", "url": u} for u in urls]
    return node


def contract(*properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": "orders-contract",
        "version": "1.0.0",
        "schema": [{"name": "orders", "properties": list(properties)}],
    }


def rows(before: dict[str, Any], after: dict[str, Any]) -> list[Change]:
    return [c for c in compare(before, after).changes if c.code in BINDING_ROWS]


def only(changes: list[Change]) -> Change:
    assert len(changes) == 1, changes
    return changes[0]


def test_the_classifier_version_is_bumped_for_the_binding_rows() -> None:
    assert CLASSIFIER_VERSION == "odcs-compat-2"
    assert BINDING_CODES == (
        "term-binding-changed",
        "term-pin-moved",
        "term-binding-removed",
        "term-binding-added",
    )


def test_same_term_and_major_is_no_binding_change() -> None:
    document = contract(prop("amount", url(TERM_A, 1)))
    assert binding_changes(document, copy.deepcopy(document)) == []
    assert compare(document, copy.deepcopy(document)).changes == ()


def test_a_url_host_change_with_the_same_term_and_major_is_no_binding_change() -> None:
    before = contract(prop("amount", url(TERM_A, 1)))
    after = contract(prop("amount", url(TERM_A.upper(), 1, host="https://other.example") + "/"))
    assert binding_changes(before, after) == []
    assert rows(before, after) == []


def test_a_pin_moved_to_another_major_of_the_same_term_is_breaking() -> None:
    before = contract(prop("id"), prop("amount", url(TERM_A, 1)))
    after = contract(prop("id"), prop("amount", url(TERM_A, 2)))

    change = only(rows(before, after))
    assert (change.code, change.cls, change.element_kind) == (
        "term-pin-moved",
        "breaking",
        "property",
    )
    assert change.path == "schema.orders.properties.amount"
    assert change.attribute == "authoritativeDefinitions"
    assert (change.before, change.after) == (f"{TERM_A}/1", f"{TERM_A}/2")
    assert change.pointer_before == "/schema/0/properties/1/authoritativeDefinitions/0/url"
    assert change.pointer_after == "/schema/0/properties/1/authoritativeDefinitions/0/url"


def test_linking_a_column_to_a_different_term_is_breaking() -> None:
    before = contract(prop("amount", url(TERM_A, 1)))
    after = contract(prop("amount", url(TERM_B, 1)))

    change = only(rows(before, after))
    assert (change.code, change.cls) == ("term-binding-changed", "breaking")
    assert (change.before, change.after) == (f"{TERM_A}/1", f"{TERM_B}/1")


def test_a_removed_binding_is_a_warning() -> None:
    before = contract(prop("amount", url(TERM_A, 1)))
    after = contract(prop("amount"))

    change = only(rows(before, after))
    assert (change.code, change.cls) == ("term-binding-removed", "warning")
    assert (change.before, change.after) == (f"{TERM_A}/1", None)
    assert change.pointer_after is None


def test_an_added_binding_is_info() -> None:
    before = contract(prop("amount"))
    after = contract(prop("amount", url(TERM_A, 3)))

    change = only(rows(before, after))
    assert (change.code, change.cls) == ("term-binding-added", "info")
    assert (change.before, change.after) == (None, f"{TERM_A}/3")
    assert change.pointer_before is None


def test_a_removed_or_added_property_gets_no_binding_row() -> None:
    bound = contract(prop("id"), prop("amount", url(TERM_A, 1)))
    unbound = contract(prop("id"))

    assert binding_changes(bound, unbound) == []
    assert binding_changes(unbound, bound) == []
    codes = {c.code for c in compare(bound, unbound).changes}
    assert "property-removed" in codes
    assert not codes & BINDING_ROWS


def test_a_nested_items_property_is_paired_by_its_name_keyed_path() -> None:
    def tags(major: int) -> dict[str, Any]:
        return {
            "name": "lines",
            "logicalType": "array",
            "items": {
                "name": "line",
                "logicalType": "object",
                "properties": [prop("sku", url(TERM_A, major))],
            },
        }

    change = only(binding_changes(contract(tags(1)), contract(tags(2))))
    assert change.code == "term-pin-moved"
    assert change.path == "schema.orders.properties.lines.items.properties.sku"
    assert change.pointer_after == (
        "/schema/0/properties/0/items/properties/0/authoritativeDefinitions/0/url"
    )


def test_properties_are_paired_by_name_not_by_position() -> None:
    before = contract(prop("amount", url(TERM_A, 1)), prop("id"))
    after = contract(prop("id"), prop("amount", url(TERM_A, 1)))
    assert binding_changes(before, after) == []


def test_several_bindings_pair_pin_moves_first_then_rebinds_then_leftovers() -> None:
    # leftovers are ordered by term id, so the rows are deterministic
    term_c = "11111111-2222-4333-8444-555555555555"
    before = contract(prop("amount", url(TERM_A, 1), url(TERM_B, 1), url(term_c, 1)))
    after = contract(prop("amount", url(TERM_A, 2)))

    got = [(c.code, c.before, c.after) for c in binding_changes(before, after)]
    assert got == [
        ("term-pin-moved", f"{TERM_A}/1", f"{TERM_A}/2"),
        ("term-binding-removed", f"{term_c}/1", None),
        ("term-binding-removed", f"{TERM_B}/1", None),
    ]


def test_a_plain_link_is_not_a_binding() -> None:
    before = contract(prop("amount", "https://wiki.example/amount"))
    after = contract(prop("amount", "https://wiki.example/money"))
    assert binding_changes(before, after) == []


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"schema": "x"},
        {"schema": [1, {"name": 5, "properties": []}, {"name": "o", "properties": "x"}]},
        {"schema": [{"name": "o", "properties": [1, {"properties": []}, {"name": None}]}]},
    ],
)
def test_any_shape_is_accepted_without_a_row(document: dict[str, Any]) -> None:
    assert binding_changes(document, contract(prop("amount", url(TERM_A, 1)))) == []


def test_binding_values_are_identifiers_that_reports_may_carry() -> None:
    before = contract(prop("amount", url(TERM_A, 1)))
    after = contract(prop("amount", url(TERM_B, 1)))
    change = only(rows(before, after))
    assert value_allowed(change.element_kind, change.attribute)
    # the walk never records a value for the definitions themselves (they hold author URLs)
    raw = contract(prop("amount", authoritativeDefinitions="https://secret.example/text"))
    for walked in compare(contract(prop("amount")), raw).changes:
        assert walked.before is None
        assert walked.after is None


def test_a_rebinding_requires_a_major_and_a_removal_only_a_minor() -> None:
    before = contract(prop("amount", url(TERM_A, 1)))
    rebound = compare(before, contract(prop("amount", url(TERM_B, 1))))
    verdict = required_bump(rebound, declared="1.1.0", stable_major_floor=1)
    assert (verdict.required_bump, verdict.bump_ok, verdict.smallest_passing) == (
        "major",
        False,
        "2.0.0",
    )
    removed = compare(before, contract(prop("amount")))
    assert required_bump(removed, declared="1.0.1", stable_major_floor=1).required_bump == "minor"


def test_binding_rows_honour_the_change_cap() -> None:
    count = 1001
    before = contract(*(prop(f"c{i}", url(TERM_A, 1)) for i in range(count)))
    after = contract(*(prop(f"c{i}", url(TERM_B, 1)) for i in range(count)))

    result = compare(before, after, max_changes=1000)
    assert result.truncated is True
    assert len(result.changes) == 1000
    assert result.counts["breaking"] == count
    assert result.changes_total > len(result.changes)
