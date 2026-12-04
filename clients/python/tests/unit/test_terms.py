"""The SDK's binding extractor agrees with the server corpus, and meanings come only from the
configured API with GET requests, never from the host written in a binding URL."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pyarrow as pa
import pytest
import respx
from support.fake_server import BASE, FakeContractum, FakeVersion, term_version_json

from contractum import terms
from contractum.client import Client
from contractum.models import ColumnMeaning
from contractum.testing import TestOptions, run_test

CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "term_bindings.golden.json"
TERM = "0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"
OTHER = "0198bbbb-cccc-7ddd-8eee-ffffffffffff"


def _rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads(CORPUS.read_text(encoding="utf-8"))
    return rows


@pytest.mark.parametrize("row", _rows(), ids=lambda row: row["why"])
def test_the_extractor_agrees_with_every_corpus_row(row: dict[str, Any]) -> None:
    expected = row["binding"]
    parsed = terms.parse_binding_url(row["url"])
    if expected is None:
        assert parsed is None
    else:
        assert parsed == (UUID(expected["term_id"]), expected["major"])
    document = {
        "schema": [
            {
                "name": "orders",
                "properties": [
                    {
                        "name": "customer_id",
                        "authoritativeDefinitions": [{"type": "anything", "url": row["url"]}],
                    }
                ],
            }
        ]
    }
    found = terms.extract_bindings(document)
    assert len(found) == (0 if expected is None else 1)


def _document(*urls: str) -> dict[str, Any]:
    return {
        "schema": [
            {
                "name": "orders",
                "properties": [
                    {
                        "name": f"col{index}",
                        "authoritativeDefinitions": [{"type": "businessDefinition", "url": url}],
                    }
                    for index, url in enumerate(urls)
                ],
            }
        ]
    }


def test_bindings_are_found_in_nested_properties_and_items_in_document_order() -> None:
    url = f"/api/v1/glossary/terms/{TERM}/versions/1"
    document = {
        "schema": [
            "not a mapping",
            {"name": "x", "properties": "nope"},
            {
                "name": "orders",
                "properties": [
                    {
                        "name": "lines",
                        "authoritativeDefinitions": ["bad", {"url": 5}, {"url": url}],
                        "items": {
                            "properties": [
                                {
                                    "name": "sku",
                                    "authoritativeDefinitions": [{"url": url.replace("/1", "/2")}],
                                }
                            ]
                        },
                        "properties": [{"authoritativeDefinitions": [{"url": url}]}],
                    }
                ],
            },
        ]
    }
    found = terms.extract_bindings(document)
    assert [(b.pointer, b.column, b.major) for b in found] == [
        ("/schema/2/properties/0", "lines", 1),
        ("/schema/2/properties/0/items/properties/0", "sku", 2),
        ("/schema/2/properties/0/properties/0", None, 1),
    ]
    assert terms.extract_bindings({"schema": "x"}) == []
    assert terms.extract_bindings(["x"]) == []


def test_extraction_stops_at_the_binding_cap() -> None:
    url = f"/api/v1/glossary/terms/{TERM}/versions/1"
    found = terms.extract_bindings(_document(*([url] * (terms.MAX_BINDINGS + 5))))
    assert len(found) == terms.MAX_BINDINGS


def test_an_overlong_url_is_not_a_binding() -> None:
    url = (
        "https://h"
        + "x" * terms.MAX_BINDING_URL_CHARS
        + f"/api/v1/glossary/terms/{TERM}/versions/1"
    )
    assert terms.parse_binding_url(url) is None


def _meaning_row(term_id: str, version: str | None, *, available: bool) -> dict[str, Any]:
    return {
        "pointer": "/schema/0/properties/0",
        "binding_pointer": "/schema/0/properties/0/authoritativeDefinitions/0/url",
        "column": "col0",
        "term_id": term_id,
        "major": 1,
        "version": version,
        "recorded": True,
        "state": "approved",
        "available": available,
        "name": "Customer ID" if available else "hidden",
        "meaning": "The customer's id." if available else "hidden",
        "logical_type": "string",
        "classification": "internal" if available else "hidden",
    }


def _server(meanings: list[dict[str, Any]], status: int = 200) -> tuple[FakeContractum, str]:
    server = FakeContractum()
    contract = server.add_contract(
        "orders",
        [
            FakeVersion(
                "1.0.0",
                b"apiVersion: v3.1.0\n",
                "latest",
                meanings=meanings,
                meanings_status=status,
            )
        ],
    )
    return server, contract.contract_id


def test_version_meanings_come_from_one_get_to_the_configured_base(canary_token: str) -> None:
    server, cid = _server(
        [_meaning_row(TERM, "1.2", available=True), _meaning_row(OTHER, "1.0", available=False)]
    )
    with server, Client(BASE, token=canary_token) as client:
        first = client.meanings(cid, "1.0.0")
        again = client.meanings(cid, "1.0.0")
    assert server.targets() == [f"GET /api/v1/contracts/contracts/{cid}/versions/1.0.0/meanings"]
    assert all(r.method == "GET" and r.url.host == "contractum.example" for r in server.requests)
    assert first == again
    assert first[0].available is True
    assert (first[0].name, first[0].version, first[0].meaning) == (
        "Customer ID",
        "1.2",
        "The customer's id.",
    )
    hidden = first[1]
    assert hidden.available is False
    assert (hidden.name, hidden.meaning, hidden.classification) == (None, None, None)
    assert hidden.version == "1.0"


@pytest.mark.parametrize("status", [403, 404, 500])
def test_a_failed_meanings_call_gives_unavailable_bindings(canary_token: str, status: int) -> None:
    server, cid = _server([], status=status)
    document = _document(f"https://evil.example/api/v1/glossary/terms/{TERM}/versions/1")
    with server, Client(BASE, token=canary_token) as client:
        found = client.meanings(cid, "1.0.0", document=document)
        none = client.meanings(cid, "1.0.0")
    assert [(m.available, m.column, m.major) for m in found] == [(False, "col0", 1)]
    assert none == []
    assert len(server.requests) == 1


def test_a_transport_error_gives_unavailable_meanings(canary_token: str) -> None:
    document = _document(f"/api/v1/glossary/terms/{TERM}/versions/1")
    with respx.mock(base_url=BASE) as router:
        router.get(path__regex=".*").mock(side_effect=httpx.ConnectError("down"))
        transport = httpx.Client(base_url=BASE)
        found = terms.resolve_file_meanings(transport, document)
        versions = terms.resolve_meanings(transport, UUID(TERM), "1.0.0", document)
    assert [m.available for m in found] == [False]
    assert [m.available for m in versions] == [False]


def test_file_meanings_never_request_the_binding_host(canary_token: str) -> None:
    server = FakeContractum()
    server.terms[f"{TERM}/1"] = term_version_json(TERM, "1.3", "Customer ID", "Who ordered.")
    server.terms[f"{OTHER}/2"] = 403
    document = _document(
        f"https://evil.example/api/v1/glossary/terms/{TERM}/versions/1",
        f"https://evil.example:8443/api/v1/glossary/terms/{TERM}/versions/1/",
        f"http://evil.example/api/v1/glossary/terms/{OTHER}/versions/2",
        "https://evil.example/glossary/customer-id",
    )
    with server, Client(BASE, token=canary_token) as client:
        found = client.document_meanings(document)
        client.document_meanings(document)
    assert sorted(server.targets()) == sorted(
        [
            f"GET /api/v1/glossary/terms/{TERM}/versions/1",
            f"GET /api/v1/glossary/terms/{OTHER}/versions/2",
        ]
    )
    assert {r.url.host for r in server.requests} == {"contractum.example"}
    assert [(m.column, m.available, m.version, m.name) for m in found] == [
        ("col0", True, "1.3", "Customer ID"),
        ("col1", True, "1.3", "Customer ID"),
        ("col2", False, None, None),
    ]
    assert found[0].meaning == "Who ordered."
    assert found[0].state == "approved"


def test_wire_rows_that_are_malformed_are_skipped() -> None:
    good = _meaning_row(TERM, "1.0", available=True)
    rows = terms.meanings_from_wire(
        {"bindings": ["x", {"pointer": "/a"}, {**good, "major": "x"}, good]}
    )
    assert len(rows) == 1
    assert terms.meanings_from_wire({"bindings": None}) == []


def test_offline_meanings_carry_the_recorded_versions() -> None:
    document = _document(
        f"/api/v1/glossary/terms/{TERM}/versions/1", f"/api/v1/glossary/terms/{OTHER}/versions/2"
    )
    found = terms.offline_meanings(document, [(UUID(TERM), 1, "1.4")])
    assert [(m.version, m.available) for m in found] == [("1.4", False), (None, False)]


def test_a_report_carries_the_meanings_of_the_tested_object_only() -> None:
    document = {
        "apiVersion": "v3.1.0",
        "kind": "DataContract",
        "id": "urn:two",
        "version": "1.0.0",
        "status": "active",
        "schema": [
            {"name": name, "properties": [{"name": "id", "logicalType": "string"}]}
            for name in ("orders", "customers")
        ],
    }
    meanings = [
        ColumnMeaning(
            pointer=f"/schema/{index}/properties/0",
            column="id",
            term_id=UUID(TERM),
            major=1,
            available=False,
        )
        for index in (0, 1)
    ]
    report = run_test(
        document,
        pa.table({"id": ["a"]}),
        options=TestOptions(object_name="customers"),
        meanings=meanings,
    )
    assert [m.pointer for m in report.meanings] == ["/schema/1/properties/0"]
