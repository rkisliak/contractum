"""Term facts on the run request (BIND-02, D-R2): keyed, budgeted and never caller-scoped.

The run payload carries ``term_facts`` when contracts resolved any; a save over
``dc_odcs.TERM_WIRE_MAX_BYTES`` drops them (validation then reports the bindings unverifiable) and
a publish over it is 422 ``glossary-facts-too-large``. The pure state mapping of
``glossary.facts`` is pinned here too.
"""

from __future__ import annotations

import inspect
import json
import uuid
from typing import Any

import httpx
import pytest
from dc_auth.authorizer import FolderFacts
from dc_contracts.glossary import facts as term_facts_module
from dc_contracts.glossary.facts import _state_of, chain_of, wire_size, within_budget
from dc_contracts.settings import ContractsSettings
from dc_contracts.validation_client import GateContext, ValidationClient
from dc_core.problems import ProblemError
from dc_odcs import TERM_WIRE_MAX_BYTES, term_fact_key

pytestmark = pytest.mark.unit

BEARER = "caller-token"  # noqa: S105 - a test token, not a secret
FOLDER_ID = uuid.UUID("0b9f3d8e-6c1a-4f61-9a55-1f1d7f2a0c01")
TERM_ID = "0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"
FACTS = FolderFacts(
    id=FOLDER_ID,
    kind="team",
    slug="team",
    path="root.org.project.team",
    ancestor_ids=(FOLDER_ID,),
    organization_id=None,
    archived=False,
)
ANSWER = {"report": {"summary": {"publishable": True}}, "content_sha256": "x"}


def approved_fact() -> dict[str, Any]:
    return {
        "state": "approved",
        "term_id": TERM_ID,
        "major": 1,
        "version": "1.0",
        "logical_type": "string",
        "format": None,
        "unit": None,
        "classification": "internal",
        "pii": False,
        "allowed_values": [],
    }


def huge_facts() -> dict[str, dict[str, Any]]:
    value = "\U0001f600" * 200  # 12 escaped bytes per character
    out: dict[str, dict[str, Any]] = {}
    for index in range(10):
        fact = approved_fact() | {"allowed_values": [value] * 100}
        out[term_fact_key(str(uuid.UUID(int=index + 1)), 1)] = fact
    return out


class Capture:
    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.payloads.append(json.loads(request.content))
        return httpx.Response(200, json=ANSWER)


def client(capture: Capture) -> ValidationClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(capture), base_url="http://validation")
    return ValidationClient(http, ContractsSettings())


def ctx(term_facts: dict[str, dict[str, Any]] | None) -> GateContext:
    return GateContext(
        contract_id=uuid.uuid4(),
        draft_id=uuid.uuid4(),
        facts=FACTS,
        bearer=BEARER,
        term_facts=term_facts,
    )


async def test_payload_carries_term_facts_under_their_key() -> None:
    capture = Capture()
    facts = {term_fact_key(TERM_ID, 1): approved_fact()}
    await client(capture).run(ctx(facts), b"{}", "application/json", "save")
    assert capture.payloads[0]["term_facts"] == facts


async def test_payload_without_resolved_facts_has_no_member() -> None:
    capture = Capture()
    await client(capture).run(ctx(None), b"{}", "application/json", "save")
    assert "term_facts" not in capture.payloads[0]


async def test_save_over_the_budget_drops_the_facts() -> None:
    capture = Capture()
    facts = huge_facts()
    assert not within_budget(facts)
    await client(capture).run(ctx(facts), b"{}", "application/json", "save")
    assert "term_facts" not in capture.payloads[0]


async def test_publish_over_the_budget_is_refused_before_the_call() -> None:
    capture = Capture()
    with pytest.raises(ProblemError) as exc:
        await client(capture).run(ctx(huge_facts()), b"{}", "application/json", "publish")
    assert exc.value.status == 422
    assert exc.value.slug == "glossary-facts-too-large"
    assert capture.payloads == []


def test_wire_size_counts_ascii_escaped_compact_json() -> None:
    facts = {term_fact_key(TERM_ID, 1): approved_fact() | {"unit": "é"}}
    encoded = json.dumps({"term_facts": facts}, ensure_ascii=True, separators=(",", ":"))
    assert wire_size(facts) == len(encoded)
    assert wire_size(facts) <= TERM_WIRE_MAX_BYTES


def test_canonical_key_is_lowercase() -> None:
    assert term_fact_key(TERM_ID.upper(), 7) == f"{TERM_ID}/7"


def test_chain_appends_the_folder_once() -> None:
    root, team = uuid.uuid4(), uuid.uuid4()
    assert chain_of((root,), team) == (root, team)
    assert chain_of((root, team), team) == (root, team)


@pytest.mark.parametrize(
    ("term_state", "current", "major", "minor", "expected"),
    [
        ("approved", 2, 2, 0, "approved"),
        ("approved", 2, 1, 3, "superseded"),
        ("approved", 2, 3, None, "not_found"),
        ("approved", 2, 1, None, "not_found"),
        ("deprecated", 2, 1, 0, "deprecated"),
        ("deprecated", 2, 2, 1, "deprecated"),
        ("deprecated", 2, 5, None, "not_found"),
        ("proposed", None, 1, None, "proposed"),
        ("proposed", None, 2, None, "not_found"),
        ("rejected", None, 1, None, "not_found"),
        ("withdrawn", None, 1, None, "not_found"),
    ],
)
def test_state_mapping(
    term_state: str, current: int | None, major: int, minor: int | None, expected: str
) -> None:
    assert _state_of(term_state, current, major, minor) == expected


def test_resolver_takes_no_caller() -> None:
    """The signature is the proof that two publishers get the same facts (BIND-02)."""
    for name in ("resolve_term_facts", "recheck_term_facts", "facts_for_bindings"):
        parameters = inspect.signature(getattr(term_facts_module, name)).parameters
        assert not {"principal", "authorizer", "scopes"} & set(parameters)
