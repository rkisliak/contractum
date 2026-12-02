"""The seeded platform rule set odcs-glossary in real runs (Phase 22, D-R6; BIND-06, BIND-07).

Migration 0011 seeds it mandatory and in warn grace, like odcs-consistency (0006). Its rules read
the cel-2 ``refs.terms`` facts that contracts sends as ``term_facts`` on the internal run route.
In grace a broken binding is reported but never blocks; after ``enforce-now`` the error rules
block; a ROOT pause makes the set non-blocking again. A binding to a deprecated term gives only
the ``term-binding-current`` warning, which never blocks. The tests run against the stack's
migrated database with the seed kept (``platform_seed=True``).
"""

from __future__ import annotations

import base64
import importlib
import uuid
from typing import Any

import pytest
import sqlalchemy as sa
import yaml
from dc_rules.model import content_sha256
from dc_validation.seed import (
    ODCS_GLOSSARY_NAME,
    ODCS_GLOSSARY_V1,
    PLATFORM_GLOSSARY_SEED_EVENT_ID,
    PLATFORM_ODCS_GLOSSARY_ID,
    PLATFORM_ODCS_GLOSSARY_V1_ID,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

BASE = "/api/v1/validation"
SET_ID = str(PLATFORM_ODCS_GLOSSARY_ID)
TERM_ID = "0198c001-0000-7000-8000-000000000001"
TERM_URL = f"https://contractum.example.invalid/api/v1/glossary/terms/{TERM_ID}/versions/1"
TERM_KEY = f"{TERM_ID}/1"
RULE_KEYS = [rule.key for rule in ODCS_GLOSSARY_V1.rules]
MESSAGES = {rule.key: rule.message for rule in ODCS_GLOSSARY_V1.rules}
COLUMN_POINTER = "/schema/0/properties/0"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def contract() -> dict[str, Any]:
    """A valid ODCS 3.2 contract with one column bound to the term as the picker writes it."""
    return {
        "kind": "DataContract",
        "apiVersion": "v3.2.0",
        "id": "urn:datacontract:test:parcels",
        "version": "1.0.0",
        "status": "active",
        "schema": [
            {
                "name": "parcels",
                "properties": [
                    {
                        "name": "parcel_size",
                        "logicalType": "string",
                        "classification": "internal",
                        "enum": [{"value": "S"}, {"value": "M"}, {"value": "L"}],
                        "authoritativeDefinitions": [
                            {"type": "glossary", "url": TERM_URL, "description": "Parcel Size"}
                        ],
                    }
                ],
            }
        ],
    }


def fact(state: str) -> dict[str, Any]:
    if state in ("proposed", "not_found"):
        return {"state": state, "term_id": TERM_ID, "major": 1}
    return {
        "state": state,
        "term_id": TERM_ID,
        "major": 1,
        "version": "1.0",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "allowed_values": ["S", "M", "L"],
    }


def items_contract() -> dict[str, Any]:
    """:func:`contract` with the same binding on the ``items`` of an array column."""
    document = contract()
    (column,) = document["schema"][0]["properties"]
    document["schema"][0]["properties"] = [
        {"name": column["name"], "logicalType": "array", "items": column}
    ]
    return document


async def post_run(
    stack: Any,
    folder: str,
    token: str,
    term_facts: dict[str, Any] | None,
    document: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "mode": "publish",
        "media_type": "application/yaml",
        "document_b64": base64.b64encode(
            yaml.safe_dump(document or contract(), sort_keys=False).encode()
        ).decode(),
        "attachments": [],
        "attachments_revision": 0,
        "contract_id": str(uuid.uuid4()),
        "draft_id": str(uuid.uuid4()),
    }
    if term_facts is not None:
        body["term_facts"] = term_facts
    response = await stack.client.post(
        f"/internal/v1/validation/folders/{folder}/runs", json=body, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


async def team_editor(stack: Any) -> tuple[Any, str]:
    chain = await stack.chain()
    token, principal = stack.token("ed")
    stack.grant_sql(principal, "team_editor", chain.team)
    return chain, token


def glossary(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in body["report"]["findings"] if f["rule_set"]["name"] == ODCS_GLOSSARY_NAME]


def judged(body: dict[str, Any]) -> list[tuple[str, str, str, bool]]:
    """(rule key, severity, mode, blocking) of every odcs-glossary finding."""
    return sorted((f["rule_key"], f["severity"], f["mode"], f["blocking"]) for f in glossary(body))


def pins(body: dict[str, Any]) -> list[tuple[int, str]]:
    return [(p["version"], p["mode"]) for p in body["pins"] if p["name"] == ODCS_GLOSSARY_NAME]


async def enforce_now(stack: Any) -> None:
    response = await stack.client.post(
        f"{BASE}/folders/{stack.root_id}/platform-rule-sets/{SET_ID}/versions/1/enforce-now",
        headers=auth(stack.admin_token),
    )
    assert response.status_code == 200, response.text


async def test_an_unresolved_binding_warns_in_grace_blocks_when_enforced_and_not_when_paused(
    make_stack: Any,
) -> None:
    async with make_stack(platform_seed=True) as stack:
        chain, editor = await team_editor(stack)
        not_found = {TERM_KEY: fact("not_found")}

        grace = await post_run(stack, chain.team, editor, not_found)

        assert judged(grace) == [("term-binding-resolves", "error", "warn", False)]
        (finding,) = glossary(grace)
        assert finding["outcome"] == "fail"
        assert finding["source"] == "mandatory"
        assert finding["rule_set"]["scope"] == "platform"
        assert finding["location"]["pointer"] == COLUMN_POINTER
        assert finding["message"] == MESSAGES["term-binding-resolves"]  # static, no term text
        assert grace["report"]["summary"]["publishable"] is True
        assert pins(grace) == [(1, "warn")]

        await enforce_now(stack)
        enforced = await post_run(stack, chain.team, editor, not_found)

        assert judged(enforced) == [("term-binding-resolves", "error", "enforce", True)]
        assert enforced["report"]["summary"]["publishable"] is False
        assert pins(enforced) == [(1, "enforce")]

        paused = await stack.client.put(
            f"{BASE}/folders/{stack.root_id}/platform-rule-sets/{SET_ID}/paused",
            json={"paused": True},
            headers=auth(stack.admin_token),
        )
        assert paused.status_code == 200, paused.text
        relaxed = await post_run(stack, chain.team, editor, not_found)

        assert judged(relaxed) == [("term-binding-resolves", "error", "warn", False)]
        assert relaxed["report"]["summary"]["publishable"] is True


async def test_a_binding_on_array_items_blocks_like_a_column_binding(make_stack: Any) -> None:
    async with make_stack(platform_seed=True) as stack:
        chain, editor = await team_editor(stack)
        await enforce_now(stack)

        body = await post_run(
            stack, chain.team, editor, {TERM_KEY: fact("not_found")}, items_contract()
        )

        assert judged(body) == [("term-binding-resolves-items", "error", "enforce", True)]
        (finding,) = glossary(body)
        assert finding["location"]["pointer"] == f"{COLUMN_POINTER}/items"
        assert body["report"]["summary"]["publishable"] is False


async def test_a_deprecated_or_superseded_binding_only_warns_even_when_enforced(
    make_stack: Any,
) -> None:
    async with make_stack(platform_seed=True) as stack:
        chain, editor = await team_editor(stack)
        await enforce_now(stack)

        for state in ("deprecated", "superseded"):
            body = await post_run(stack, chain.team, editor, {TERM_KEY: fact(state)})

            assert judged(body) == [("term-binding-current", "warning", "enforce", False)], state
            assert body["report"]["summary"]["publishable"] is True

        proposed = await post_run(stack, chain.team, editor, {TERM_KEY: fact("proposed")})
        assert judged(proposed) == [("term-binding-proposed", "warning", "enforce", False)]
        assert proposed["report"]["summary"]["publishable"] is True


async def test_a_conforming_or_unverifiable_binding_has_no_glossary_finding(
    make_stack: Any,
) -> None:
    async with make_stack(platform_seed=True) as stack:
        chain, editor = await team_editor(stack)
        await enforce_now(stack)

        for term_facts in ({TERM_KEY: fact("approved")}, None):
            body = await post_run(stack, chain.team, editor, term_facts)

            assert glossary(body) == [], term_facts
            assert body["report"]["summary"]["publishable"] is True

        differing = {TERM_KEY: {**fact("approved"), "classification": "restricted"}}
        weaker = await post_run(stack, chain.team, editor, differing)
        assert judged(weaker) == [("bound-column-conforms", "error", "enforce", True)]
        assert weaker["report"]["summary"]["publishable"] is False


async def test_the_root_available_rule_sets_list_the_glossary_set(make_stack: Any) -> None:
    async with make_stack(platform_seed=True) as stack:
        response = await stack.get(
            f"{BASE}/folders/{stack.root_id}/available-rule-sets", token=stack.admin_token
        )

        assert response.status_code == 200, response.text
        item = next(i for i in response.json()["items"] if i["name"] == ODCS_GLOSSARY_NAME)
        assert item["id"] == SET_ID
        assert item["latest_version"] == 1
        assert item["mandatory"] is True
        assert [(r["version_no"], r["mode"]) for r in item["resolved"]] == [(1, "warn")]


async def test_the_seed_is_stored_with_the_constant_hash_in_warn_grace_and_is_idempotent(
    make_stack: Any,
) -> None:
    async with make_stack(platform_seed=True) as stack:
        module = importlib.import_module(
            "dc_validation.migrations.versions.0011_seed_glossary_rule_set"
        )
        engine = sa.create_engine(stack.validation_db_url)
        try:
            for _ in range(2):
                with engine.begin() as connection:
                    for statement in module.seed_statements():
                        connection.execute(statement)
        finally:
            engine.dispose()

        sets = stack.validation_sql("SELECT * FROM rule_set WHERE name = %s", ODCS_GLOSSARY_NAME)
        assert len(sets) == 1
        assert sets[0]["scope"] == "platform"
        assert sets[0]["folder_id"] is None
        assert sets[0]["mandatory"] is True
        assert sets[0]["publish_counter"] == 1
        assert sets[0]["created_by"] == "system:validation-seed"
        (version,) = stack.validation_sql(
            "SELECT *, enforce_at > now() + interval '13 days' AS in_grace"
            " FROM rule_set_version WHERE rule_set_id = %s",
            SET_ID,
        )
        assert str(version["id"]) == str(PLATFORM_ODCS_GLOSSARY_V1_ID)
        assert (version["version_no"], version["dsl_version"]) == (1, "cel-2")
        assert version["rule_keys"] == RULE_KEYS
        assert version["content_sha256"] == content_sha256(ODCS_GLOSSARY_V1)
        # Version 1 starts in warn grace (DC_MANDATORY_WARN_DAYS, 14 by default).
        assert version["in_grace"] is True
        events = stack.validation_sql(
            "SELECT * FROM outbox WHERE event_id = %s", PLATFORM_GLOSSARY_SEED_EVENT_ID
        )
        assert len(events) == 1
        assert events[0]["action"] == "ruleset.version_published"
        assert events[0]["after"]["version"]["content_sha256"] == content_sha256(ODCS_GLOSSARY_V1)
