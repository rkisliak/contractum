"""Native findings of the mandatory glossary-binding switch (MAND-01 to MAND-05).

Without a switch a matching unbound column only warns; under ``matching`` it is required, under
``every`` every unbound column is; each blocks only once its level is enforced and, for a match,
once the key's own grace has passed. Opted-out columns get an info finding, bound columns
nothing, and a binding to a proposed term is refused under a switch.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from dc_odcs import OPT_OUT_PROPERTY, OPT_OUT_VALUE
from dc_validation.glossary import (
    BINDING_OPTOUT,
    BINDING_PROPOSED,
    BINDING_REQUIRED,
    BINDING_SUGGESTED,
    glossary_findings,
    json_path,
)
from dc_validation.glossary_policy import NO_POLICY, PolicyRow, resolve_glossary_policy
from dc_validation.report import ValidationFindingOut, build_report

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
FOLDER = uuid.UUID("00000000-0000-7000-8000-000000000001")
TERM = "0198c001-0000-7000-8000-000000000001"
URL = f"https://dc.example/api/v1/glossary/terms/{TERM}/versions/1"
LONG_AGO = NOW - timedelta(days=400)
OPT_OUT = {"property": OPT_OUT_PROPERTY, "value": OPT_OUT_VALUE, "description": "surrogate key"}


def document(*properties: dict[str, Any]) -> dict[str, Any]:
    return {"apiVersion": "v3.1.0", "schema": [{"name": "order", "properties": list(properties)}]}


def bound(name: str) -> dict[str, Any]:
    return {"name": name, "authoritativeDefinitions": [{"type": "glossary", "url": URL}]}


def policy(mode: str, enforce_at: datetime, grace: int = 14) -> Any:
    return resolve_glossary_policy(
        [
            PolicyRow(
                folder_id=FOLDER,
                mode="every" if mode == "every" else "matching",
                matching_enforce_at=enforce_at,
                every_enforce_at=enforce_at if mode == "every" else None,
                grace_days=grace,
            )
        ],
        NOW,
    )


def codes(findings: list[ValidationFindingOut]) -> list[tuple[str, str, bool]]:
    return [(f.rule_key, f.location.pointer, f.blocking) for f in findings]


P0 = "/schema/0/properties/0"
P1 = "/schema/0/properties/1"


def test_without_a_switch_a_matching_column_only_warns() -> None:
    doc = document({"name": "customer_code"}, {"name": "unrelated"})
    [finding] = glossary_findings(doc, {}, {"customer code": LONG_AGO}, NO_POLICY, NOW)
    assert finding.rule_key == BINDING_SUGGESTED
    assert finding.severity == "warning"
    assert finding.mode == "warn"
    assert finding.blocking is False
    assert finding.source == "native"
    assert finding.location.pointer == P0
    assert finding.location.path == "$.schema[0].properties[0]"


def test_no_keys_and_no_switch_give_nothing() -> None:
    assert glossary_findings(document({"name": "x"}), {}, {}, NO_POLICY, NOW) == []


def test_matching_enforced_blocks_a_matching_unbound_column() -> None:
    doc = document({"name": "customer_code"}, {"name": "unrelated"})
    enforced = policy("matching", NOW - timedelta(days=1))
    [finding] = glossary_findings(doc, {}, {"customer code": LONG_AGO}, enforced, NOW)
    assert (finding.rule_key, finding.blocking, finding.mode) == (BINDING_REQUIRED, True, "enforce")
    assert finding.severity == "error"


def test_matching_in_its_grace_only_warns_with_the_time_it_blocks() -> None:
    at = NOW + timedelta(days=3)
    [finding] = glossary_findings(
        document({"name": "customer_code"}),
        {},
        {"customer code": LONG_AGO},
        policy("matching", at),
        NOW,
    )
    assert (finding.rule_key, finding.blocking, finding.mode) == (BINDING_REQUIRED, False, "warn")
    assert finding.enforce_at == at


def test_a_newly_approved_key_warns_until_its_own_grace_ends() -> None:
    enforced = policy("matching", NOW - timedelta(days=30), grace=14)
    since = NOW - timedelta(days=2)
    [finding] = glossary_findings(
        document({"name": "customer_code"}), {}, {"customer code": since}, enforced, NOW
    )
    assert finding.blocking is False
    assert finding.mode == "warn"
    assert finding.enforce_at == since + timedelta(days=14)
    [later] = glossary_findings(
        document({"name": "customer_code"}),
        {},
        {"customer code": since},
        enforced,
        since + timedelta(days=14),
    )
    assert later.blocking is True


def test_bound_and_opted_out_columns() -> None:
    doc = document(bound("customer_code"), {"name": "legacy_code", "customProperties": [OPT_OUT]})
    keys = {"customer code": LONG_AGO, "legacy code": LONG_AGO}
    findings = glossary_findings(
        doc, {URL: {"state": "approved"}}, keys, policy("every", LONG_AGO), NOW
    )
    assert codes(findings) == [(BINDING_OPTOUT, P1, False)]
    assert findings[0].severity == "info"
    # an opted-out column gets its info finding with no switch too
    assert codes(glossary_findings(doc, {}, keys, NO_POLICY, NOW)) == [(BINDING_OPTOUT, P1, False)]


def test_every_requires_each_unbound_column_with_the_every_enforcement() -> None:
    doc = document(
        {"name": "anything", "properties": [{"name": "nested"}]},
        bound("customer_code"),
        {"logicalType": "string"},  # no name: not a column
    )
    findings = glossary_findings(doc, {}, {}, policy("every", NOW - timedelta(days=1)), NOW)
    assert codes(findings) == [
        (BINDING_REQUIRED, P0, True),
        (BINDING_REQUIRED, f"{P0}/properties/0", True),
    ]
    in_grace = glossary_findings(doc, {}, {}, policy("every", NOW + timedelta(days=1)), NOW)
    assert [f.blocking for f in in_grace] == [False, False]


def test_matching_enforced_and_every_in_grace_still_block_a_match() -> None:
    rows = [
        PolicyRow(FOLDER, "every", NOW - timedelta(days=60), NOW + timedelta(days=5), 14),
    ]
    mixed = resolve_glossary_policy(rows, NOW)
    doc = document({"name": "customer_code"}, {"name": "unrelated"})
    findings = glossary_findings(doc, {}, {"customer code": LONG_AGO}, mixed, NOW)
    assert codes(findings) == [(BINDING_REQUIRED, P0, True), (BINDING_REQUIRED, P1, False)]


def test_reserved_names_match_only_through_the_qualified_key() -> None:
    doc = document({"name": "id"})
    assert glossary_findings(doc, {}, {"id": LONG_AGO}, NO_POLICY, NOW) == []
    [finding] = glossary_findings(doc, {}, {"order id": LONG_AGO}, NO_POLICY, NOW)
    assert finding.rule_key == BINDING_SUGGESTED


@pytest.mark.parametrize("state", ["proposed"])
def test_a_proposed_binding_blocks_under_an_enforced_switch(state: str) -> None:
    doc = document(bound("customer_code"))
    facts = {URL: {"state": state}}
    pointer = f"{P0}/authoritativeDefinitions/0/url"
    [finding] = glossary_findings(doc, facts, {}, policy("matching", NOW - timedelta(days=1)), NOW)
    assert (finding.rule_key, finding.location.pointer, finding.blocking) == (
        BINDING_PROPOSED,
        pointer,
        True,
    )
    [warned] = glossary_findings(doc, facts, {}, policy("matching", NOW + timedelta(days=1)), NOW)
    assert warned.blocking is False
    assert warned.mode == "warn"
    assert glossary_findings(doc, facts, {}, NO_POLICY, NOW) == []


@pytest.mark.parametrize(
    "state", ["approved", "superseded", "deprecated", "not_found", "unverifiable"]
)
def test_other_binding_states_are_left_to_the_rule_set(state: str) -> None:
    doc = document(bound("customer_code"))
    assert glossary_findings(doc, {URL: {"state": state}}, {}, policy("every", LONG_AGO), NOW) == []


def test_findings_carry_fixed_text_and_pointers_only() -> None:
    secret = "customer_code_TOPSECRET"
    findings = glossary_findings(
        document({"name": secret, "description": "TOPSECRET"}),
        {},
        {},
        policy("every", LONG_AGO),
        NOW,
    )
    assert findings
    assert "TOPSECRET" not in str([f.model_dump() for f in findings])


def test_json_path_of_a_pointer() -> None:
    assert json_path("/schema/0/properties/2/items/properties/1") == (
        "$.schema[0].properties[2].items.properties[1]"
    )
    assert json_path("") == "$"


def test_advisory_findings_are_listed_after_rule_findings_and_never_block() -> None:
    from dc_odcs import validate_structure

    doc = document({"name": "customer_code"})
    advisory = glossary_findings(doc, {}, {"customer code": LONG_AGO}, NO_POLICY, NOW)
    blocking = glossary_findings(
        doc, {}, {"customer code": LONG_AGO}, policy("matching", LONG_AGO), NOW
    )
    report = build_report(
        validate_structure({"apiVersion": "v3.1.0"}, "v3.1.0"),
        [],
        {},
        [],
        native_findings=[*advisory, *blocking],
        max_findings=1,
    )
    assert report.summary.blocking_count == 1
    assert [f.rule_key for f in report.findings] == [BINDING_REQUIRED]
    assert report.findings_truncated
