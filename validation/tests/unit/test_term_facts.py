"""Term facts become ``refs.terms`` (BIND-02, D-R1): keyed by the URL as written, fail closed.

Contracts sends one fact per ``"<uuid>/<major>"``; validation maps every binding URL of the
document (any host) to it. A binding without a fact is ``unverifiable``. A wire key that is not
canonical is a 422 for the whole request.
"""

from __future__ import annotations

import base64
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from dc_auth.authorizer import FolderFacts
from dc_auth.principal import Principal
from dc_validation.api.runs import _shape_problem
from dc_validation.facts import ValidationTermFactIn, build_refs, summarise_refs, term_facts
from dc_validation.runs import ValidationRunIn, decode_request
from dc_validation.settings import ValidationSettings
from pydantic import ValidationError

pytestmark = pytest.mark.unit

TERM = "0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"
OTHER = "0198aaaa-bbbb-7ccc-8ddd-ffffffffffff"
URL = f"https://dc.example/api/v1/glossary/terms/{TERM}/versions/1"
FACT = {
    "state": "approved",
    "term_id": TERM,
    "major": 1,
    "version": "1.4",
    "logical_type": "string",
    "format": None,
    "unit": None,
    "classification": "internal",
    "pii": False,
    "allowed_values": ["A", "B"],
}


def doc(*urls: str) -> dict[str, Any]:
    return {
        "apiVersion": "v3.1.0",
        "schema": [
            {
                "name": "orders",
                "properties": [
                    {"name": f"c{index}", "authoritativeDefinitions": [{"url": url, "type": "x"}]}
                    for index, url in enumerate(urls)
                ],
            }
        ],
    }


def body(term_facts: Any) -> dict[str, Any]:
    return {
        "mode": "save",
        "media_type": "application/json",
        "document_b64": base64.b64encode(b"{}").decode(),
        "term_facts": term_facts,
    }


def test_an_approved_fact_is_exposed_under_the_document_url() -> None:
    refs = term_facts(doc(URL), {f"{TERM}/1": ValidationTermFactIn.model_validate(FACT)})
    assert refs == {URL: FACT}


def test_a_binding_without_a_fact_is_unverifiable() -> None:
    assert term_facts(doc(URL), None) == {URL: {"state": "unverifiable"}}
    assert term_facts(doc(URL), {}) == {URL: {"state": "unverifiable"}}


def test_any_host_and_a_relative_url_map_to_the_same_fact() -> None:
    relative = f"/api/v1/glossary/terms/{TERM.upper()}/versions/1/"
    other_host = f"http://elsewhere.invalid/api/v1/glossary/terms/{TERM}/versions/1"
    refs = term_facts(
        doc(URL, relative, other_host), {f"{TERM}/1": ValidationTermFactIn.model_validate(FACT)}
    )
    assert refs == {URL: FACT, relative: FACT, other_host: FACT}


def test_another_major_needs_its_own_fact() -> None:
    url2 = URL[:-1] + "2"
    refs = term_facts(doc(URL, url2), {f"{TERM}/1": ValidationTermFactIn.model_validate(FACT)})
    assert refs[url2] == {"state": "unverifiable"}


def test_unresolved_states_keep_only_what_was_sent() -> None:
    fact = {"state": "not_found", "term_id": OTHER, "major": 1}
    url = URL.replace(TERM, OTHER)
    assert term_facts(doc(url), {f"{OTHER}/1": ValidationTermFactIn.model_validate(fact)}) == {
        url: fact
    }


def test_the_run_request_carries_term_facts_to_the_decoded_request() -> None:
    parsed = ValidationRunIn.model_validate(body({f"{TERM}/1": FACT}))
    request = decode_request(parsed)
    assert request.term_facts is not None
    assert request.term_facts[f"{TERM}/1"].version == "1.4"


@pytest.mark.parametrize(
    "key",
    [
        URL,
        TERM.upper() + "/1",
        f"{TERM}/0",
        f"{TERM}/01",
        f"{TERM}/1234567",
        f"{TERM}/1\n",
        TERM,
    ],
)
def test_a_non_canonical_key_is_422(key: str) -> None:
    run_body = body({key: FACT})
    with pytest.raises(ValidationError) as exc:
        ValidationRunIn.model_validate(run_body)
    problem = _shape_problem(exc.value)
    assert problem.status == 422
    assert problem.slug == "validation-error"


@pytest.mark.parametrize(
    "change",
    [
        {"state": "unverifiable"},
        {"state": "found"},
        {"meaning": "secret"},
        {"allowed_values": ["x"] * 101},
        {"allowed_values": ["x" * 201]},
        {"format": "f" * 65},
        {"unit": "u" * 33},
        {"version": "1" * 24},
    ],
)
def test_fact_fields_are_capped_and_closed(change: dict[str, Any]) -> None:
    run_body = body({f"{TERM}/1": FACT | change})
    with pytest.raises(ValidationError):
        ValidationRunIn.model_validate(run_body)


def test_more_facts_than_bindings_allowed_is_422() -> None:
    many = {f"{uuid.UUID(int=index)}/1": {"state": "not_found"} for index in range(1001)}
    run_body = body(many)
    with pytest.raises(ValidationError):
        ValidationRunIn.model_validate(run_body)


async def test_build_refs_adds_the_terms_key() -> None:
    folder = FolderFacts(
        id=uuid.uuid4(),
        kind="team",
        slug="t",
        path="t",
        ancestor_ids=(),
        organization_id=None,
        archived=False,
    )
    principal = Principal(
        id="fake:ed", type="user", display="Ed", issuer="x", subject="e", via="jwt"
    )
    refs = await build_refs(
        SimpleNamespace(settings=ValidationSettings()),
        principal,
        folder,
        doc(URL),
        None,
        sent_terms={f"{TERM}/1": ValidationTermFactIn.model_validate(FACT)},
    )
    assert refs["terms"] == {URL: FACT}
    assert summarise_refs(refs) is not None
