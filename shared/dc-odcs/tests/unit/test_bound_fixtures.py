"""Contracts with picker-bound columns pass the platform gate and the vendored ODCS schemas.

``tests/golden/picker_columns.json`` holds, per glossary term, the ODCS property the contract field
picker writes for each ODCS version; the UI keeps a byte-identical copy and checks its mapping
against it. The bound fixtures are built from those properties (top level, inside an object's
``properties`` and inside an array's ``items``), so this test proves the picker's output is valid
ODCS and is recognised as a binding. The same fixtures are the input of the opt-in Data Contract
CLI lint oracle (``tests/oracle/test_lint_oracle.py``).
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from dc_odcs import (
    TERM_BINDING_PATH,
    extract_contract_refs,
    extract_term_bindings,
    iter_properties,
    parse_contract,
    parse_term_binding_url,
    validate_structure,
)

pytestmark = pytest.mark.unit

TESTS = Path(__file__).resolve().parents[1]
GOLDEN = TESTS / "golden" / "picker_columns.json"
ROWS: list[dict[str, Any]] = json.loads(GOLDEN.read_text(encoding="utf-8"))
VERSIONS = ("v3.1.0", "v3.2.0")
FIXTURES = {
    "v3.1.0": (TESTS / "fixtures" / "bound-v3.1.0.json", "application/json"),
    "v3.2.0": (TESTS / "fixtures" / "bound-v3.2.0.yaml", "application/yaml"),
}
ORIGIN = "https://contractum.example.invalid"
CONTRACT_LINK = "0198d001-0000-7000-8000-0000000000aa"

# Where each golden row sits in both fixtures: (property pointer, row name).
PLACES = [
    ("/schema/0/properties/2", "allowed values and a unit"),
    ("/schema/0/properties/3", "a minimal term with no optional fields"),
    ("/schema/0/properties/4/properties/0", "a term with synonyms"),
    ("/schema/0/properties/4/properties/1", "a format on a string"),
    ("/schema/0/properties/5/items/properties/0", "a format on a type without format is left out"),
]


def row(name: str) -> dict[str, Any]:
    return next(item for item in ROWS if item["name"] == name)


def parsed(version: str) -> tuple[bytes, Any]:
    path, media_type = FIXTURES[version]
    raw = path.read_bytes()
    return raw, parse_contract(raw, media_type)


def test_the_golden_covers_the_picker_cases() -> None:
    assert len(ROWS) >= 4
    names = [item["name"] for item in ROWS]
    assert len(set(names)) == len(names)
    for item in ROWS:
        assert set(item["expected"]) == set(VERSIONS)
        assert item["origin"] == ORIGIN
    terms = [item["term"] for item in ROWS]
    assert any(term["allowed_values"] and term["unit"] for term in terms)
    assert any(term["format"] and term["logical_type"] == "string" for term in terms)
    assert any(term["synonyms"] for term in terms)
    assert any(
        not (term["format"] or term["examples"] or term["allowed_values"])
        and not (term["synonyms"] or term["unit"])
        for term in terms
    )


@pytest.mark.parametrize("item", ROWS, ids=[item["name"] for item in ROWS])
def test_each_golden_property_is_the_documented_shape_per_version(item: dict[str, Any]) -> None:
    term = item["term"]
    v31, v32 = item["expected"]["v3.1.0"], item["expected"]["v3.2.0"]
    for prop in (v31, v32):
        assert prop["description"] == term["meaning"]
        assert prop["classification"] == term["classification"]
        assert prop["authoritativeDefinitions"] == [
            {
                "type": "glossary",
                "url": f"{ORIGIN}{TERM_BINDING_PATH}{term['term_id']}/versions/{term['major']}",
                "description": term["name"],
            }
        ]
        assert parse_term_binding_url(prop["authoritativeDefinitions"][0]["url"]) == (
            term["term_id"],
            term["major"],
        )
    # 3.1.0 has no enum and no property synonyms; allowed values become an invalidValues check.
    assert "enum" not in v31
    assert "synonyms" not in v31
    if term["allowed_values"]:
        assert v32["enum"] == [{"value": value} for value in term["allowed_values"]]
        assert v31["quality"] == [
            {
                "metric": "invalidValues",
                "arguments": {"validValues": term["allowed_values"]},
                "mustBe": 0,
            }
        ]
    if term["unit"]:
        assert v32["customProperties"] == [
            {"property": "unit", "value": term["unit"], "vendor": "contractum"}
        ]
        assert v31["customProperties"] == [{"property": "unit", "value": term["unit"]}]


@pytest.mark.parametrize("version", VERSIONS)
def test_the_fixture_passes_the_gate_and_keeps_its_bytes(version: str) -> None:
    raw, contract = parsed(version)
    assert contract.api_version == version
    assert contract.content_sha256 == hashlib.sha256(raw).hexdigest()
    assert contract.size_bytes == len(raw)


@pytest.mark.parametrize("version", VERSIONS)
def test_the_fixture_is_valid_against_its_vendored_schema(version: str) -> None:
    _, contract = parsed(version)
    report = validate_structure(contract.document, version)
    assert report.valid, report.errors
    assert report.error_count == 0


@pytest.mark.parametrize("version", VERSIONS)
def test_the_fixture_has_exactly_the_expected_bindings(version: str) -> None:
    _, contract = parsed(version)
    found = [
        (binding.property_pointer, binding.term_id, binding.major)
        for binding in extract_term_bindings(contract.document)
    ]
    expected = [
        (pointer, row(name)["term"]["term_id"], row(name)["term"]["major"])
        for pointer, name in PLACES
    ]
    assert found == expected


@pytest.mark.parametrize("version", VERSIONS)
def test_the_only_contract_link_is_the_ordinary_one(version: str) -> None:
    _, contract = parsed(version)
    refs = extract_contract_refs(contract.document)
    assert [(ref.kind, ref.value, ref.pointer) for ref in refs] == [
        ("contract_uuid", CONTRACT_LINK, "/schema/0/properties/0/authoritativeDefinitions/0/url")
    ]


@pytest.mark.parametrize("version", VERSIONS)
def test_every_bound_property_equals_its_golden_property(version: str) -> None:
    _, contract = parsed(version)
    properties = dict(iter_properties(contract.document))
    for pointer, name in PLACES:
        assert properties[pointer] == row(name)["expected"][version], (pointer, name)


@pytest.mark.parametrize("version", VERSIONS)
def test_the_fixture_keeps_an_unbound_column(version: str) -> None:
    _, contract = parsed(version)
    bound = {binding.property_pointer for binding in extract_term_bindings(contract.document)}
    unbound = [
        pointer
        for pointer, prop in iter_properties(contract.document)
        if pointer not in bound and prop.get("logicalType") not in ("object", "array")
    ]
    assert "/schema/0/properties/1" in unbound


def test_the_three_two_properties_are_not_valid_on_three_one() -> None:
    """The per-version split matters: 3.2.0's enum and synonyms break a 3.1.0 contract."""
    _, contract = parsed("v3.1.0")
    for item in ROWS:
        v32 = item["expected"]["v3.2.0"]
        if "enum" not in v32 and "synonyms" not in v32:
            continue
        document = copy.deepcopy(contract.document)
        document["schema"][0]["properties"][2] = v32
        assert not validate_structure(document, "v3.1.0").valid, item["name"]
