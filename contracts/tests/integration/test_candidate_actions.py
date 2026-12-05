"""Steward decisions on candidates: fix the meaning, merge, dismiss, promote; authority and 404s.

Two Teams of one Organization publish contracts whose columns form two candidates. A Data
Steward of the Organization fixes a meaning, merges, dismisses (for good) and promotes to a
Proposed term that waits in the review queue: nothing is approved or bound. Each decision is one
audited write without texts. A reader who sees the candidate but may not curate gets 403; a
hidden and an unknown candidate get the same 404; a closed candidate answers 409.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
CANDIDATES = f"{GLOSSARY}/candidates"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
SECRET_TEXT = "meaning-marker-5d1f"
STRIP = ("instance", "request_id")


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def document(odcs_id: str, table: str, columns: list[tuple[str, str]]) -> bytes:
    lines = [
        "apiVersion: v3.2.0",
        "kind: DataContract",
        f"id: {odcs_id}",
        'version: "1.0.0"',
        "status: active",
        f"name: {table.title()}",
        "schema:",
        f"  - name: {table}",
        "    properties:",
    ]
    for name, logical in columns:
        lines += [f"      - name: {name}", f"        logicalType: {logical}"]
    return ("\n".join(lines) + "\n").encode()


async def published(stack: Any, folder: str, body: bytes) -> None:
    contract_id, draft_id, etag = await stack.create_contract(folder, body)
    response = await stack.publish(contract_id, draft_id, etag)
    assert response.status_code == 201, response.text


async def detect(stack: Any) -> None:
    await stack.contracts_app.state.candidate_detector.pass_once()


def assert_problem(response: httpx.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    assert body["type"] == f"urn:dc:problem:{slug}"
    return body


def same_problem(first: httpx.Response, second: httpx.Response) -> bool:
    return {k: v for k, v in first.json().items() if k not in STRIP} == {
        k: v for k, v in second.json().items() if k not in STRIP
    }


async def candidate_ids(stack: Any) -> dict[str, str]:
    """Open candidates by their first sample key, as the admin sees them."""
    page = await stack.client.get(CANDIDATES, headers=bearer(stack.admin_token))
    return {item["sample_keys"][0]: item["id"] for item in page.json()["items"]}


def events(stack: Any, sql: Sql, candidate_id: str) -> list[dict[str, Any]]:
    return sql(
        stack.contracts_db_url,
        "SELECT action, before, after FROM outbox WHERE aggregate_type = 'glossary_candidate' "
        "AND aggregate_id = %s ORDER BY id",
        candidate_id,
    )


async def setup(stack: Any) -> tuple[Any, str, dict[str, str]]:
    chain = await stack.chain()
    other_team = await stack.team_in_org(chain.org, "other")
    columns = [("customer_email", "string"), ("order_total", "number")]
    await published(stack, chain.team, document("urn:c:a", "customers", columns))
    await published(
        stack,
        other_team,
        document("urn:c:b", "orders", [("CustomerEmail", "string"), ("OrderTotal", "number")]),
    )
    await detect(stack)
    ids = await candidate_ids(stack)
    assert set(ids) == {"customer email", "order total"}
    return chain, other_team, ids


async def test_fix_merge_and_dismiss_are_audited_and_dismissal_persists(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain, other_team, ids = await setup(stack)
        steward, steward_id = stack.token("steward")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        email, total = ids["customer email"], ids["order total"]

        detail = await stack.client.get(f"{CANDIDATES}/{email}", headers=bearer(steward))
        assert detail.json()["can_act"] is True
        assert detail.json()["meaning"] is None

        fixed = await stack.client.patch(
            f"{CANDIDATES}/{email}",
            json={"name": "Customer Email", "definition": SECRET_TEXT, "logical_type": "string"},
            headers=bearer(steward),
        )
        assert fixed.status_code == 200, fixed.text
        assert fixed.json()["meaning"] == {
            "name": "Customer Email",
            "definition": SECRET_TEXT,
            "logical_type": "string",
        }
        [updated] = events(stack, sql, email)
        assert updated["action"] == "glossary_candidate.updated"
        assert updated["after"]["fields"] == ["name", "definition", "logical_type"]
        assert SECRET_TEXT not in json.dumps(updated)
        assert "Customer Email" not in json.dumps(updated)
        too_long = await stack.client.patch(
            f"{CANDIDATES}/{email}", json={"definition": "x" * 2001}, headers=bearer(steward)
        )
        assert too_long.status_code == 422

        # Merge: itself and an unknown target are refused alike; a real merge moves the keys.
        for target in (email, UNKNOWN):
            assert_problem(
                await stack.client.post(
                    f"{CANDIDATES}/{email}/merge",
                    json={"into_candidate_id": target},
                    headers=bearer(steward),
                ),
                422,
                "candidate-merge-refused",
            )
        merged = await stack.client.post(
            f"{CANDIDATES}/{total}/merge",
            json={"into_candidate_id": email},
            headers=bearer(steward),
        )
        assert merged.status_code == 200, merged.text
        assert merged.json()["id"] == email
        assert set(merged.json()["sample_keys"]) == {"customer email", "order total"}
        [merge_event] = events(stack, sql, total)
        assert merge_event["action"] == "glossary_candidate.merged"
        assert merge_event["after"]["state"] == "merged"
        assert merge_event["after"]["merged_into_id"] == email
        assert merge_event["after"]["keys_moved"] == 1
        # The merged candidate is closed.
        assert_problem(
            await stack.client.post(
                f"{CANDIDATES}/{total}/dismiss", json={"reason": "x"}, headers=bearer(steward)
            ),
            404,  # it has no evidence of its own left, so nobody sees it any more
            "not-found",
        )

        # Dismiss: a reason is required; the candidate stays dismissed through detection.
        empty = await stack.client.post(
            f"{CANDIDATES}/{email}/dismiss", json={"reason": " "}, headers=bearer(steward)
        )
        assert empty.status_code == 422
        dismissed = await stack.client.post(
            f"{CANDIDATES}/{email}/dismiss",
            json={"reason": f"Not a business term {SECRET_TEXT}"},
            headers=bearer(steward),
        )
        assert dismissed.status_code == 200, dismissed.text
        assert dismissed.json()["state"] == "dismissed"
        dismiss_event = events(stack, sql, email)[-1]
        assert dismiss_event["action"] == "glossary_candidate.dismissed"
        assert dismiss_event["after"]["decided_by"] == steward_id
        assert SECRET_TEXT not in json.dumps(dismiss_event)
        [row] = sql(
            stack.contracts_db_url,
            "SELECT dismiss_reason, decided_at FROM glossary_candidate WHERE id = %s",
            email,
        )
        assert row["dismiss_reason"].endswith(SECRET_TEXT)
        assert row["decided_at"] is not None

        third = await stack.team_in_org(chain.org, "third")
        await published(stack, third, document("urn:c:c", "leads", [("customer_email", "string")]))
        await detect(stack)
        again = await stack.client.get(f"{CANDIDATES}/{email}", headers=bearer(steward))
        assert again.json()["state"] == "dismissed"
        assert len(again.json()["evidence"]) >= 3
        assert_problem(
            await stack.client.patch(
                f"{CANDIDATES}/{email}", json={"name": "Again"}, headers=bearer(steward)
            ),
            409,
            "candidate-closed",
        )
        assert (await candidate_ids(stack)) == {}


async def test_authority_and_404_parity_on_every_action(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack() as stack:
        chain, other_team, ids = await setup(stack)
        email = ids["customer email"]
        reader, reader_id = stack.token("reader")
        outsider, outsider_id = stack.token("outsider")
        other = await stack.chain()
        # An Organization admin sees the candidate and the Organization's glossary, but may not
        # curate it (403). A plain reader holds no glossary:read there, so the authorizer hides
        # the folder from it (404).
        stack.grant_sql(reader_id, "org_admin", chain.org)
        stack.grant_sql(outsider_id, "data_steward", other.org)
        detail = await stack.client.get(f"{CANDIDATES}/{email}", headers=bearer(reader))
        assert detail.json()["can_act"] is False
        # A curator's notes show only to curators.
        curator, curator_id = stack.token("curator")
        stack.grant_sql(curator_id, "data_steward", chain.org)
        fixed = await stack.client.patch(
            f"{CANDIDATES}/{email}",
            json={"definition": "A draft only curators read."},
            headers=bearer(curator),
        )
        assert fixed.json()["meaning"]["definition"] == "A draft only curators read."
        seen_by_reader = await stack.client.get(f"{CANDIDATES}/{email}", headers=bearer(reader))
        assert seen_by_reader.json()["meaning"] is None
        assert seen_by_reader.json()["term_id"] is None
        assert seen_by_reader.json()["merged_into_id"] is None
        actions: list[tuple[str, str, dict[str, Any]]] = [
            ("PATCH", "", {"name": "Customer Email"}),
            ("POST", "/merge", {"into_candidate_id": ids["order total"]}),
            ("POST", "/dismiss", {"reason": "no"}),
            (
                "POST",
                "/promote",
                {
                    "folder_id": chain.org,
                    "name": "Customer Email",
                    "meaning": "m",
                    "logical_type": "string",
                    "classification": "internal",
                    "pii": True,
                    "owner": {"type": "user", "id": reader_id},
                },
            ),
        ]
        before = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")
        for method, suffix, body in actions:
            seen = await stack.client.request(
                method, f"{CANDIDATES}/{email}{suffix}", json=body, headers=bearer(reader)
            )
            assert_problem(seen, 403, "forbidden")
            hidden = await stack.client.request(
                method, f"{CANDIDATES}/{email}{suffix}", json=body, headers=bearer(outsider)
            )
            unknown = await stack.client.request(
                method, f"{CANDIDATES}/{UNKNOWN}{suffix}", json=body, headers=bearer(outsider)
            )
            assert_problem(hidden, 404, "not-found")
            assert_problem(unknown, 404, "not-found")
            assert same_problem(hidden, unknown)
            anonymous = await stack.client.request(
                method, f"{CANDIDATES}/{email}{suffix}", json=body
            )
            assert anonymous.status_code == 401
        assert sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox") == before


async def test_promote_creates_a_proposed_term_and_nothing_more(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain, other_team, ids = await setup(stack)
        email = ids["customer email"]
        steward, steward_id = stack.token("steward")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        other = await stack.chain()
        stack.grant_sql(steward_id, "data_steward", other.org)

        def body(folder: str, name: str = "Customer Email") -> dict[str, Any]:
            return {
                "folder_id": folder,
                "name": name,
                "meaning": "The address a customer receives mail at.",
                "logical_type": "string",
                "classification": "confidential",
                "pii": True,
                "owner": {"type": "user", "id": steward_id},
            }

        async def promote(payload: dict[str, Any], token: str = steward) -> httpx.Response:
            response: httpx.Response = await stack.client.post(
                f"{CANDIDATES}/{email}/promote", json=payload, headers=bearer(token)
            )
            return response

        # Outside the partition (another Organization, ROOT, an unknown folder): one 422.
        for folder in (other.org, stack.root_id, UNKNOWN):
            assert_problem(await promote(body(folder)), 422, "candidate-target-refused")
        # A name an approved visible term of the chain holds: 409 like the propose route.
        taken = await stack.client.post(
            f"{GLOSSARY}/folders/{chain.org}/terms",
            json={k: v for k, v in body(chain.org, "Email Address").items() if k != "folder_id"},
            headers=bearer(steward),
        )
        assert taken.status_code == 201, taken.text
        approve = await stack.client.post(
            f"{GLOSSARY}/proposals/{taken.json()['proposal']['id']}/approve",
            json={},
            headers=bearer(stack.admin_token),
        )
        assert approve.status_code == 200, approve.text
        assert_problem(await promote(body(chain.team, "Email Address")), 409, "term-name-taken")
        state = sql(
            stack.contracts_db_url, "SELECT state FROM glossary_candidate WHERE id = %s", email
        )
        assert state == [{"state": "open"}]

        promoted = await promote(body(chain.team))
        assert promoted.status_code == 201, promoted.text
        result = promoted.json()
        assert result["candidate_id"] == email
        [term] = sql(
            stack.contracts_db_url,
            "SELECT state, folder_id::text AS folder FROM glossary_term WHERE id = %s",
            result["term_id"],
        )
        assert term == {"state": "proposed", "folder": chain.team}
        [version] = sql(
            stack.contracts_db_url,
            "SELECT state FROM glossary_term_version WHERE id = %s",
            result["version_id"],
        )
        assert version == {"state": "proposed"}
        bindings = sql(
            stack.contracts_db_url,
            "SELECT count(*) AS n FROM contract_term_binding WHERE term_id = %s",
            result["term_id"],
        )
        assert bindings == [{"n": 0}]
        queue = await stack.client.get(
            f"{GLOSSARY}/review-queue", headers=bearer(stack.admin_token)
        )
        assert result["version_id"] in {item["version_id"] for item in queue.json()["items"]}
        [event] = [e for e in events(stack, sql, email) if e["action"].endswith("promoted")]
        assert event["after"]["term_id"] == result["term_id"]
        assert event["after"]["version_id"] == result["version_id"]
        assert event["after"]["state"] == "promoted"

        # Closed: a second promotion is 409; new look-alikes keep it promoted.
        assert_problem(await promote(body(chain.team, "Other Name")), 409, "candidate-closed")
        third = await stack.team_in_org(chain.org, "third")
        await published(stack, third, document("urn:c:c", "leads", [("customer_email", "string")]))
        await detect(stack)
        again = await stack.client.get(f"{CANDIDATES}/{email}", headers=bearer(steward))
        assert again.json()["state"] == "promoted"
        assert again.json()["term_id"] == result["term_id"]

        # An archived target folder is refused before anything is written.
        second = (await candidate_ids(stack))["order total"]
        archived = await stack.identity.post(
            f"/api/v1/identity/folders/{chain.project}/archive", headers=bearer(stack.admin_token)
        )
        assert archived.status_code == 200, archived.text
        refused = await stack.client.post(
            f"{CANDIDATES}/{second}/promote",
            json=body(chain.team, "Order Total"),
            headers=bearer(steward),
        )
        assert_problem(refused, 409, "folder-archived")


async def test_an_archived_organization_takes_no_decision(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack() as stack:
        chain, _, ids = await setup(stack)
        email = ids["customer email"]
        steward, steward_id = stack.token("steward")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        archived = await stack.identity.post(
            f"/api/v1/identity/folders/{chain.org}/archive", headers=bearer(stack.admin_token)
        )
        assert archived.status_code == 200, archived.text
        before = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")
        for method, suffix, body in (
            ("PATCH", "", {"name": "Customer Email"}),
            ("POST", "/merge", {"into_candidate_id": ids["order total"]}),
            ("POST", "/dismiss", {"reason": "no"}),
        ):
            refused = await stack.client.request(
                method, f"{CANDIDATES}/{email}{suffix}", json=body, headers=bearer(steward)
            )
            assert_problem(refused, 409, "folder-archived")
        assert sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox") == before
