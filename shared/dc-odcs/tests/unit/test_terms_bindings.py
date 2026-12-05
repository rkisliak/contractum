"""Column bindings (BIND-01): recognised by glossary URL path on any host, capped, never by type.

The golden corpus ``tests/golden/term_bindings.json`` pins both detectors: every row says what the
binding parser and the contract link extractor answer for one URL, and no URL is both.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dc_odcs import (
    GLOSSARY_LINK_TYPE,
    MAX_TERM_BINDINGS,
    TERM_BINDING_PATH,
    TermBinding,
    TooManyLinks,
    extract_contract_refs,
    extract_term_bindings,
    iter_properties,
    parse_term_binding_url,
)

pytestmark = pytest.mark.unit

CORPUS = Path(__file__).resolve().parents[1] / "golden" / "term_bindings.json"
ROWS: list[dict[str, Any]] = json.loads(CORPUS.read_text(encoding="utf-8"))

TERM = "0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"
OTHER = "0198bbbb-cccc-7ddd-8eee-ffffffffffff"


def url(term: str = TERM, major: int = 1, host: str = "https://contractum.example.com") -> str:
    return f"{host}{TERM_BINDING_PATH}{term}/versions/{major}"


def link(target: str, kind: str = GLOSSARY_LINK_TYPE) -> dict[str, str]:
    return {"type": kind, "url": target, "description": "Customer ID"}


def doc(*properties: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"schema": [{"name": "orders", "properties": list(properties)}], **extra}


def test_the_constants_are_the_recorded_format() -> None:
    assert GLOSSARY_LINK_TYPE == "glossary"
    assert TERM_BINDING_PATH == "/api/v1/glossary/terms/"
    assert MAX_TERM_BINDINGS == 1000


def test_the_corpus_is_large_and_covers_both_detectors() -> None:
    assert len(ROWS) >= 24
    assert any(row["binding"] for row in ROWS)
    assert any(row["contract_ref"] for row in ROWS)
    assert any(row["binding"] is None and row["contract_ref"] is None for row in ROWS)


@pytest.mark.parametrize("row", ROWS, ids=[row["why"] for row in ROWS])
def test_every_corpus_row_matches_both_detectors(row: dict[str, Any]) -> None:
    assert not (row["binding"] and row["contract_ref"])
    parsed = parse_term_binding_url(row["url"])
    binding = None if parsed is None else {"term_id": parsed[0], "major": parsed[1]}
    assert binding == row["binding"]
    refs = extract_contract_refs({"authoritativeDefinitions": [{"url": row["url"]}]})
    contract_ref = None if not refs else {"kind": refs[0].kind, "value": refs[0].value}
    assert contract_ref == row["contract_ref"]


def test_a_url_longer_than_2048_characters_is_never_read() -> None:
    long_host = "https://" + "h" * 2048
    assert parse_term_binding_url(url(host=long_host)) is None
    assert parse_term_binding_url(url(host="https://" + "h" * 1900)) == (TERM, 1)


def test_a_trailing_newline_is_not_a_binding() -> None:
    assert parse_term_binding_url(url() + "\n") is None


def test_bindings_in_properties_nested_properties_and_items_in_document_order() -> None:
    document = doc(
        {"name": "customer_id", "authoritativeDefinitions": [link(url(major=1))]},
        {
            "name": "address",
            "logicalType": "object",
            "properties": [
                {"name": "city", "authoritativeDefinitions": [link(url(OTHER, 2))]},
            ],
        },
        {
            "name": "lines",
            "logicalType": "array",
            "items": {
                "logicalType": "object",
                "authoritativeDefinitions": [link(url(major=3))],
                "properties": [
                    {"name": "sku", "authoritativeDefinitions": [link(url(OTHER, 4))]},
                ],
            },
        },
    )
    assert extract_term_bindings(document) == [
        TermBinding(
            TERM,
            1,
            "/schema/0/properties/0/authoritativeDefinitions/0/url",
            "/schema/0/properties/0",
        ),
        TermBinding(
            OTHER,
            2,
            "/schema/0/properties/1/properties/0/authoritativeDefinitions/0/url",
            "/schema/0/properties/1/properties/0",
        ),
        TermBinding(
            TERM,
            3,
            "/schema/0/properties/2/items/authoritativeDefinitions/0/url",
            "/schema/0/properties/2/items",
        ),
        TermBinding(
            OTHER,
            4,
            "/schema/0/properties/2/items/properties/0/authoritativeDefinitions/0/url",
            "/schema/0/properties/2/items/properties/0",
        ),
    ]


def test_glossary_urls_outside_schema_properties_are_plain_links() -> None:
    document = {
        "authoritativeDefinitions": [link(url())],
        "schema": [
            {"name": "orders", "authoritativeDefinitions": [link(url())], "properties": []},
        ],
    }
    assert extract_term_bindings(document) == []


def test_the_link_type_is_ignored() -> None:
    document = doc(
        {"name": "a", "authoritativeDefinitions": [link(url(), "businessDefinition")]},
        {"name": "b", "authoritativeDefinitions": [{"url": url(major=2)}]},
        {"name": "c", "authoritativeDefinitions": [link("https://example.com/x")]},
    )
    assert [(b.major, b.property_pointer) for b in extract_term_bindings(document)] == [
        (1, "/schema/0/properties/0"),
        (2, "/schema/0/properties/1"),
    ]


def test_a_glossary_binding_is_never_a_contract_link() -> None:
    document = doc({"name": "a", "authoritativeDefinitions": [link(url())]})
    assert extract_contract_refs(document) == []


@pytest.mark.parametrize(
    "document",
    [
        None,
        [],
        "x",
        {"schema": 1},
        {"schema": [1, {"properties": 2}, {"properties": [3, {"items": [1]}]}]},
        doc({"authoritativeDefinitions": 1}, {"authoritativeDefinitions": [1, {"url": 2}]}),
    ],
)
def test_odd_shapes_are_accepted(document: Any) -> None:
    assert extract_term_bindings(document) == []


def test_iter_properties_walks_every_property_shape() -> None:
    document = doc(
        {"name": "a", "properties": [{"name": "a1"}], "items": {"properties": [{"name": "a2"}]}},
        {"name": "b"},
    )
    assert [pointer for pointer, _ in iter_properties(document)] == [
        "/schema/0/properties/0",
        "/schema/0/properties/0/properties/0",
        "/schema/0/properties/0/items",
        "/schema/0/properties/0/items/properties/0",
        "/schema/0/properties/1",
    ]


def test_1000_bindings_return_and_binding_1001_raises() -> None:
    columns = [
        {"name": f"c{i}", "authoritativeDefinitions": [link(url(major=i + 1))]}
        for i in range(MAX_TERM_BINDINGS)
    ]
    assert len(extract_term_bindings(doc(*columns))) == MAX_TERM_BINDINGS
    columns.append({"name": "extra", "authoritativeDefinitions": [link(url(major=5000))]})
    document = doc(*columns)
    with pytest.raises(TooManyLinks) as excinfo:
        extract_term_bindings(document)
    assert (excinfo.value.kind, excinfo.value.limit) == ("term", MAX_TERM_BINDINGS)


def test_a_repeated_binding_counts_toward_the_cap() -> None:
    column = {"name": "a", "authoritativeDefinitions": [link(url()), link(url())]}
    document = doc(column)
    with pytest.raises(TooManyLinks):
        extract_term_bindings(document, max_bindings=1)


def test_a_deeply_nested_document_does_not_recurse() -> None:
    node: dict[str, Any] = {"name": "leaf", "authoritativeDefinitions": [link(url())]}
    for _ in range(5000):
        node = {"name": "n", "properties": [node]}
    bindings = extract_term_bindings(doc(node))
    assert len(bindings) == 1
    assert bindings[0].property_pointer == "/schema/0/properties/0" + "/properties/0" * 5000
