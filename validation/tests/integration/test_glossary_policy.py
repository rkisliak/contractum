"""The per-folder glossary binding switch through the real routes (MAND-01 to MAND-05).

Set and read, inheritance and the stricter-only rule, who may set it, the audit events, a run that
warns in the grace and blocks once the switch is enforced, and the folder purge.
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

BASE = "/api/v1/validation"
LONG_AGO = "2020-01-01T00:00:00+00:00"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def policy_url(folder: str) -> str:
    return f"{BASE}/folders/{folder}/glossary-policy"


async def put(stack: Any, folder: str, mode: str, token: str | None = None) -> Any:
    return await stack.client.put(
        policy_url(folder), json={"mode": mode}, headers=auth(token or stack.admin_token)
    )


def contract(*columns: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "DataContract",
        "apiVersion": "v3.1.0",
        "id": "urn:datacontract:test:orders",
        "version": "1.0.0",
        "status": "active",
        "schema": [{"name": "order", "properties": list(columns)}],
    }


async def post_run(
    stack: Any, folder: str, document: dict[str, Any], term_keys: dict[str, Any]
) -> dict[str, Any]:
    body = {
        "mode": "save",
        "media_type": "application/json",
        "document_b64": base64.b64encode(json.dumps(document).encode()).decode(),
        "term_keys": term_keys,
    }
    response = await stack.client.post(
        f"/internal/v1/validation/folders/{folder}/runs",
        json=body,
        headers=auth(stack.admin_token),
    )
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


def switch(body: dict[str, Any]) -> list[tuple[str, str, str, bool]]:
    return [
        (f["rule_key"], f["location"]["pointer"], f["mode"], f["blocking"])
        for f in body["report"]["findings"]
        if f["rule_key"].startswith("glossary-binding-")
    ]


def actions(stack: Any) -> list[str]:
    return [a for a in stack.outbox_actions() if a.startswith("glossary_policy.")]


async def test_set_read_inherit_stricter_only_and_audit(make_stack: Any) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        before = datetime.now(UTC)
        answer = await put(stack, chain.org, "matching")
        assert answer.status_code == 200, answer.text
        own = answer.json()["own"]
        assert own["mode"] == "matching"
        assert own["every_enforce_at"] is None
        assert own["grace_days"] == 14
        assert own["revision"] == 1
        stamped = datetime.fromisoformat(own["matching_enforce_at"])
        assert before + timedelta(days=13) < stamped < before + timedelta(days=15)

        # The folder's own row reads back (the rollback after the read must not expire it first).
        read_own = await stack.get(policy_url(chain.org))
        assert read_own.status_code == 200, read_own.text
        assert read_own.json()["own"] == own
        assert read_own.json()["effective"]["matching"]["source_folder_id"] == chain.org

        team = await stack.get(policy_url(chain.team))
        assert team.status_code == 200, team.text
        body = team.json()
        assert body["own"] is None
        assert body["effective"]["mode"] == "matching"
        assert body["effective"]["matching"]["source_folder_id"] == chain.org
        assert body["effective"]["matching"]["enforced"] is False
        assert body["effective"]["every"]["active"] is False

        # re-setting the same mode is a no-op without an event
        again = await put(stack, chain.org, "matching")
        assert again.status_code == 200
        assert again.json()["own"]["revision"] == 1
        # strengthening keeps matching_enforce_at
        stronger = await put(stack, chain.org, "every")
        assert stronger.status_code == 200, stronger.text
        assert stronger.json()["own"]["matching_enforce_at"] == own["matching_enforce_at"]
        assert stronger.json()["own"]["every_enforce_at"] is not None
        assert stronger.json()["own"]["revision"] == 2

        weaker = await put(stack, chain.team, "matching")
        assert weaker.status_code == 409, weaker.text
        assert weaker.json()["type"] == "urn:dc:problem:glossary-policy-weaker"
        same = await put(stack, chain.team, "every")
        assert same.status_code == 200, same.text

        cleared = await stack.client.delete(policy_url(chain.team), headers=auth(stack.admin_token))
        assert cleared.status_code == 204
        twice = await stack.client.delete(policy_url(chain.team), headers=auth(stack.admin_token))
        assert twice.status_code == 204
        assert actions(stack) == [
            "glossary_policy.set",
            "glossary_policy.set",
            "glossary_policy.set",
            "glossary_policy.cleared",
        ]
        rows = stack.validation_sql(
            "SELECT aggregate_id, scope_path::text[] AS scope, after FROM outbox"
            " WHERE action = 'glossary_policy.set' ORDER BY id"
        )
        assert rows[0]["aggregate_id"] == chain.org
        assert rows[0]["scope"][-1] == chain.org
        assert set(rows[0]["after"]) == {
            "folder_id",
            "mode",
            "matching_enforce_at",
            "every_enforce_at",
            "grace_days",
            "revision",
        }

        await stack.archive(chain.project)
        archived = await put(stack, chain.team, "every")
        assert archived.status_code == 409
        assert archived.json()["type"] == "urn:dc:problem:folder-archived"


async def test_who_may_set_the_switch(make_stack: Any) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        steward_token, steward = stack.token("steward")
        stack.grant_sql(steward, "data_steward", chain.org)
        manager_token, manager = stack.token("pm")
        stack.grant_sql(manager, "policy_manager", chain.project)
        consumer_token, consumer = stack.token("consumer")
        stack.grant_sql(consumer, "consumer", chain.team)
        stranger_token, _ = stack.token("stranger")

        assert (await put(stack, chain.org, "matching", steward_token)).status_code == 200
        assert (await put(stack, chain.project, "every", manager_token)).status_code == 200
        refused = await put(stack, chain.team, "every", consumer_token)
        assert refused.status_code == 403, refused.text
        read = await stack.get(policy_url(chain.team), token=consumer_token)
        assert read.status_code == 200, read.text
        assert read.json()["effective"]["mode"] == "every"
        hidden = await put(stack, chain.team, "every", stranger_token)
        assert hidden.status_code == 404, hidden.text
        assert (await stack.get(policy_url(chain.team), token=stranger_token)).status_code == 404
        gone = await stack.client.delete(policy_url(chain.org), headers=auth(stranger_token))
        assert gone.status_code == 404


async def test_a_run_warns_without_a_switch_and_in_the_grace(make_stack: Any) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        document = contract({"name": "customer_code"}, {"name": "notes"})
        keys = {"customer code": {"since": LONG_AGO}}
        unswitched = await post_run(stack, chain.team, document, keys)
        assert switch(unswitched) == [
            ("glossary-binding-suggested", "/schema/0/properties/0", "warn", False)
        ]
        assert unswitched["report"]["summary"]["publishable"] is True

        assert (await put(stack, chain.org, "matching")).status_code == 200
        in_grace = await post_run(stack, chain.team, document, keys)
        assert switch(in_grace) == [
            ("glossary-binding-required", "/schema/0/properties/0", "warn", False)
        ]
        assert in_grace["report"]["summary"]["publishable"] is True


async def test_an_enforced_switch_blocks_and_a_new_key_keeps_its_own_grace(
    make_stack: Any,
) -> None:
    async with make_stack(mandatory_warn_days=0) as stack:
        chain = await stack.chain()
        assert (await put(stack, chain.org, "matching")).status_code == 200
        marked = {
            "name": "legacy_code",
            "customProperties": [
                {"property": "glossaryBinding", "value": "intentionallyUnbound", "description": "x"}
            ],
        }
        document = contract({"name": "customer_code"}, {"name": "notes"}, marked)
        keys = {"customer code": {"since": LONG_AGO}, "legacy code": {"since": LONG_AGO}}
        blocked = await post_run(stack, chain.team, document, keys)
        assert switch(blocked) == [
            ("glossary-binding-required", "/schema/0/properties/0", "enforce", True),
            ("glossary-binding-optout", "/schema/0/properties/2", "warn", False),
        ]
        assert blocked["report"]["summary"]["publishable"] is False

        # a grace of 0 days: a key approved a moment ago already blocks
        fresh = {"customer code": {"since": datetime.now(UTC).isoformat()}}
        assert switch(await post_run(stack, chain.team, document, fresh))[0][3] is True

        assert (await put(stack, chain.org, "every")).status_code == 200
        every = await post_run(stack, chain.team, document, {})
        assert [(f[0], f[1], f[3]) for f in switch(every)] == [
            ("glossary-binding-required", "/schema/0/properties/0", True),
            ("glossary-binding-required", "/schema/0/properties/1", True),
            ("glossary-binding-optout", "/schema/0/properties/2", False),
        ]


async def test_the_folder_purge_removes_the_switch(make_stack: Any) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        assert (await put(stack, chain.team, "every")).status_code == 200
        purged = await stack.client.post(
            f"/internal/v1/validation/folders/{chain.team}/purge",
            headers=auth(stack.admin_token),
        )
        assert purged.status_code == 200, purged.text
        assert purged.json() == {"folder_id": chain.team, "rule_sets": 0, "rule_set_versions": 0}
        assert (
            stack.validation_sql(
                "SELECT 1 FROM glossary_policy WHERE folder_id = %s", uuid.UUID(chain.team)
            )
            == []
        )
