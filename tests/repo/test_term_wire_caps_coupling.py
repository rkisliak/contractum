"""Contracts' term-fact budget fits validation's run body cap (BIND-02, D-R2, IN-02 pattern).

Contracts sends ``term_facts`` only when ``glossary.facts.within_budget`` holds, measured on the
same encoding the run request uses. This test builds the largest request contracts can send (a
maximal document and baseline, maximal link facts and 1000 term facts just under the budget) and
proves validation's ``run_body_cap`` accepts it, and that one byte more is outside the budget, so
contracts never sends it. Lower either side only together with the other.
"""

from __future__ import annotations

import base64
import json
import uuid
from typing import Any

import pytest
from dc_contracts.glossary.facts import wire_size, within_budget
from dc_odcs import MAX_TERM_BINDINGS, MAX_VERSION_CHARS, TERM_WIRE_MAX_BYTES, term_fact_key
from dc_validation.api.runs import run_body_cap
from dc_validation.facts import MAX_LINK_FACTS, MAX_LINK_KEY_CHARS
from dc_validation.runs import ValidationRunIn
from dc_validation.settings import ValidationSettings

pytestmark = pytest.mark.unit


def fact(index: int, values: list[str]) -> dict[str, Any]:
    return {
        "state": "superseded",
        "term_id": str(uuid.UUID(int=index + 1)),
        "major": 999999,
        "version": "999999.2147483647",
        "logical_type": "timestamp",
        "format": "f" * 64,
        "unit": "u" * 32,
        "classification": "confidential",
        "pii": True,
        "allowed_values": values,
    }


def largest_term_facts() -> dict[str, dict[str, Any]]:
    """1000 facts whose encoding is within a few bytes of ``TERM_WIRE_MAX_BYTES``."""
    facts = {
        term_fact_key(str(uuid.UUID(int=i + 1)), 999999): fact(i, [])
        for i in range(MAX_TERM_BINDINGS)
    }
    big = "\U0001f600" * 200  # 2400 bytes once ASCII-escaped
    size = wire_size(facts)
    for key in facts:
        values = facts[key]["allowed_values"]
        while len(values) < 100 and size + 2400 + 4 <= TERM_WIRE_MAX_BYTES:
            values.append(big)
            size += 2400 + (2 if len(values) == 1 else 4)  # quotes, plus ", " after the first
    # Close the gap with plain values on a fact that has room: each costs its length plus 4.
    room = next(f["allowed_values"] for f in facts.values() if len(f["allowed_values"]) < 100)
    while (gap := TERM_WIRE_MAX_BYTES - wire_size(facts)) > 4 and len(room) < 100:
        room.append("a" * min(200, gap - 4))
    return facts


def maximal_request(term_facts: dict[str, dict[str, Any]]) -> bytes:
    settings = ValidationSettings()
    document = base64.b64encode(b"x" * settings.max_document_bytes).decode("ascii")
    links = {
        f"{i:04d}" + "\U0001f600" * (MAX_LINK_KEY_CHARS - 4): {
            "state": "unpublished_or_draft_only",
            "pinned_version": "1" * MAX_VERSION_CHARS,
            "pinned_published": False,
        }
        for i in range(MAX_LINK_FACTS)
    }
    payload = {
        "mode": "publish",
        "contract_id": str(uuid.uuid4()),
        "draft_id": str(uuid.uuid4()),
        "media_type": "application/yaml",
        "document_b64": document,
        "attachments": [],
        "attachments_revision": 2_147_483_647,
        "baseline": {
            "version_id": str(uuid.uuid4()),
            "semver": "1.0.0+" + "b" * (MAX_VERSION_CHARS - 6),
            "media_type": "application/yaml",
            "document_b64": document,
        },
        "stable_major_floor": 2_147_483_647,
        "ref_facts": {"contracts": links},
        "term_facts": term_facts,
    }
    # Exactly how ValidationClient.run encodes the payload.
    return json.dumps(payload).encode()


def test_the_largest_request_contracts_sends_fits_the_run_body_cap() -> None:
    facts = largest_term_facts()
    assert len(facts) == MAX_TERM_BINDINGS
    assert within_budget(facts)
    assert TERM_WIRE_MAX_BYTES - wire_size(facts) <= 4
    body = maximal_request(facts)
    assert len(body) <= run_body_cap(ValidationSettings())
    # Every fact is one validation accepts, so the request is not a 422 either.
    sample = {key: facts[key] for key in list(facts)[:3]}
    parsed = ValidationRunIn.model_validate(
        {"mode": "save", "media_type": "application/json", "document_b64": "", "term_facts": sample}
    )
    assert parsed.term_facts is not None and len(parsed.term_facts) == 3


def test_one_byte_over_the_budget_is_never_sent() -> None:
    facts = largest_term_facts()
    last = facts[list(facts)[-1]]
    while wire_size(facts) <= TERM_WIRE_MAX_BYTES:
        last["unit"] = (last["unit"] or "") + "u"
    assert wire_size(facts) == TERM_WIRE_MAX_BYTES + 1
    assert not within_budget(facts)
