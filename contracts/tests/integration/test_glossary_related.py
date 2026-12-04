"""Related terms and the pending-change hint on the term read.

A proposer links a term to up to 20 related terms, each another approved term the proposer can
see. An unknown id, a hidden term, a term that is not approved and the term itself all answer one
fixed 422 at ``/body/related_term_ids``, so the answer never tells a hidden term from a missing
one. The term read lists only the related terms the caller can see, with their state, and leaves
the rest out without a placeholder. A change that only edits related terms is minor. The term read
carries ``pending_proposal`` for callers who may read proposals in the folder, null otherwise.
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
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
REFUSED = "Each related term must be another approved term you can see."


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": f"What {name} means.",
        "synonyms": [],
        "examples": [],
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }
    body.update(overrides)
    return body


async def post(
    stack: Any, path: str, token: str, body: dict[str, Any] | None = None
) -> httpx.Response:
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(token), **({} if body is None else {"json": body})
    )
    return response


async def get(stack: Any, path: str, token: str) -> httpx.Response:
    response: httpx.Response = await stack.client.get(f"{GLOSSARY}{path}", headers=bearer(token))
    return response


async def ok(response: Any, status: int = 200) -> dict[str, Any]:
    answer: httpx.Response = await response
    assert answer.status_code == status, answer.text
    body: dict[str, Any] = answer.json()
    return body


async def approved(
    stack: Any, folder: str, proposer: str, approver: str, body: dict[str, Any]
) -> dict[str, Any]:
    proposed = await ok(post(stack, f"/folders/{folder}/terms", proposer, body), 201)
    return await ok(post(stack, f"/proposals/{proposed['proposal']['id']}/approve", approver))


def assert_related_refused(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 422, response.text
    body: dict[str, Any] = response.json()
    assert body["type"] == "urn:dc:problem:validation-error"
    assert body["errors"] == [{"pointer": "/body/related_term_ids", "detail": REFUSED}]
    return body


def stable(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in ("request_id", "instance", "trace_id")}


async def test_related_terms_are_validated_stored_and_read_with_the_callers_scopes(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.team_in_org(chain.org, "sib")
        other = await stack.chain()
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        neighbour, neighbour_id = stack.token("neighbour")
        outsider_steward, outsider_steward_id = stack.token("outsider-steward")
        outsider, outsider_id = stack.token("outsider")
        stack.grant_sql(author_id, "org_admin", chain.org)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        stack.grant_sql(neighbour_id, "team_reader", sibling)
        stack.grant_sql(outsider_steward_id, "data_steward", other.org)
        stack.grant_sql(outsider_id, "org_admin", other.org)

        customer = await approved(
            stack, chain.org, author, steward, term_body("Customer ID", author_id)
        )
        team_term = await approved(
            stack, chain.team, author, steward, term_body("Basket Line", author_id)
        )
        # Hidden from the author: a term of another Organization.
        hidden = await approved(
            stack, other.org, outsider, outsider_steward, term_body("Ledger Code", outsider_id)
        )
        pending = await ok(
            post(stack, f"/folders/{chain.org}/terms", author, term_body("Draft Thing", author_id)),
            201,
        )

        # Unknown, hidden and not approved ids answer the same fixed 422; nothing is written.
        terms_before = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM glossary_term")
        refusals = []
        for bad in (UNKNOWN, hidden["id"], pending["id"]):
            body = term_body("Order", author_id, related_term_ids=[customer["id"], bad])
            answer = await post(stack, f"/folders/{chain.org}/terms", author, body)
            refusals.append(stable(assert_related_refused(answer)))
        assert refusals[0] == refusals[1] == refusals[2]
        assert (
            sql(stack.contracts_db_url, "SELECT count(*) AS n FROM glossary_term") == terms_before
        )
        # At most 20 ids, and no id twice.
        too_many = term_body("Order", author_id, related_term_ids=[UNKNOWN] * 21)
        response = await post(stack, f"/folders/{chain.org}/terms", author, too_many)
        assert response.status_code == 422, response.text
        assert "/body/related_term_ids" in [e["pointer"] for e in response.json()["errors"]]
        twice = term_body("Order", author_id, related_term_ids=[customer["id"]] * 2)
        response = await post(stack, f"/folders/{chain.org}/terms", author, twice)
        assert response.status_code == 422, response.text

        # A valid proposal stores the ids in the given order and answers them as related terms.
        body = term_body("Order", author_id, related_term_ids=[team_term["id"], customer["id"]])
        proposed = await ok(post(stack, f"/folders/{chain.org}/terms", author, body), 201)
        order_id = proposed["id"]
        assert proposed["proposal"]["related_term_ids"] == [team_term["id"], customer["id"]]
        assert proposed["related"] == [
            {"id": team_term["id"], "name": "Basket Line", "state": "approved"},
            {"id": customer["id"], "name": "Customer ID", "state": "approved"},
        ]
        assert proposed["pending_proposal"]["version_id"] == proposed["proposal"]["id"]
        await ok(post(stack, f"/proposals/{proposed['proposal']['id']}/approve", steward))

        # The steward and the Team reader see both; the sibling Team's reader sees the Order term
        # (an ancestor term) but not the other Team's term, which is left out with no trace.
        for token in (steward, reader):
            read = await ok(get(stack, f"/terms/{order_id}", token))
            assert [r["name"] for r in read["related"]] == ["Basket Line", "Customer ID"]
        seen = await ok(get(stack, f"/terms/{order_id}", neighbour))
        assert seen["related"] == [
            {"id": customer["id"], "name": "Customer ID", "state": "approved"}
        ]
        assert team_term["id"] not in json.dumps(seen)
        assert seen["current_version"]["related_term_ids"] == [customer["id"]]
        for path in (f"/terms/{order_id}/versions", f"/terms/{order_id}/versions/1"):
            assert team_term["id"] not in json.dumps(await ok(get(stack, path, neighbour))), path
        read = await ok(get(stack, f"/terms/{order_id}/versions/1", reader))
        assert read["related_term_ids"] == [team_term["id"], customer["id"]]

        # A related term that is deprecated later keeps its link, shown with its state.
        await ok(post(stack, f"/terms/{customer['id']}/deprecate", steward))
        read = await ok(get(stack, f"/terms/{order_id}", reader))
        assert read["related"][1] == {
            "id": customer["id"],
            "name": "Customer ID",
            "state": "deprecated",
        }

        # A change may not name the term itself (the same fixed 422), nor a deprecated term.
        change = {**body, "related_term_ids": [order_id]}
        assert_related_refused(await post(stack, f"/terms/{order_id}/proposals", author, change))
        change = {**body, "related_term_ids": [customer["id"]]}
        assert_related_refused(await post(stack, f"/terms/{order_id}/proposals", author, change))


async def test_a_related_terms_change_is_minor_and_the_pending_change_is_shown_to_proposal_readers(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)

        customer = await approved(
            stack, chain.team, editor, steward, term_body("Customer ID", editor_id)
        )
        body = term_body("Order", editor_id)
        order = await approved(stack, chain.team, editor, steward, body)
        order_id = order["id"]
        assert order["related"] == []
        assert order["pending_proposal"] is None

        # Nobody sees a pending change yet.
        for token in (editor, steward, reader):
            assert (await ok(get(stack, f"/terms/{order_id}", token)))["pending_proposal"] is None

        change = {**body, "related_term_ids": [customer["id"]]}
        check = await ok(post(stack, f"/terms/{order_id}/change-check", editor, change))
        assert check["change"] == "minor"
        assert check["reason_codes"] == ["related_terms_changed"]
        assert check["provisional_version"] == "1.1"
        proposed = await ok(post(stack, f"/terms/{order_id}/proposals", editor, change), 201)
        version = proposed["proposal"]
        assert version["computed_change"] == "minor"
        assert version["version"] == "1.1"
        # The answer shows the approved version's related terms (none yet).
        assert proposed["related"] == []

        # Callers who may read proposals in the folder see the waiting change; a reader does not.
        for token in (editor, steward):
            read = await ok(get(stack, f"/terms/{order_id}", token))
            assert read["pending_proposal"] == {
                "version_id": version["id"],
                "version": "1.1",
                "proposed_by": editor_id,
                "proposed_at": version["proposed_at"],
            }
        read = await ok(get(stack, f"/terms/{order_id}", reader))
        assert read["pending_proposal"] is None
        assert read["proposal"] is None

        approved_change = await ok(post(stack, f"/proposals/{version['id']}/approve", steward))
        assert approved_change["current_version"]["version"] == "1.1"
        assert approved_change["pending_proposal"] is None
        assert approved_change["related"] == [
            {"id": customer["id"], "name": "Customer ID", "state": "approved"}
        ]
        for token in (editor, steward, reader):
            read = await ok(get(stack, f"/terms/{order_id}", token))
            assert read["pending_proposal"] is None
            assert [r["id"] for r in read["related"]] == [customer["id"]]


async def test_a_hidden_related_term_is_named_nowhere_and_survives_a_change(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.team_in_org(chain.org, "sib")
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        neighbour, neighbour_id = stack.token("neighbour")
        stack.grant_sql(author_id, "org_admin", chain.org)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        # Edits and reads proposals in the sibling Team only; reads the Organization's terms.
        stack.grant_sql(neighbour_id, "team_editor", sibling)

        secret = await approved(
            stack, chain.team, author, steward, term_body("Basket Line", author_id)
        )
        order_body = term_body("Order", author_id, related_term_ids=[secret["id"]])
        order = await approved(stack, sibling, author, steward, order_body)
        order_id = order["id"]
        version_id = order["current_version"]["id"]

        # Nothing a caller who cannot see the related term reads names it.
        reads = [
            f"/terms/{order_id}",
            f"/terms/{order_id}/versions",
            f"/terms/{order_id}/versions/1",
            f"/terms/{order_id}/history",
            f"/proposals/{version_id}",
        ]
        for path in reads:
            assert secret["id"] not in json.dumps(await ok(get(stack, path, neighbour))), path

        # That caller cannot send the hidden id back, so a change keeps it.
        unchanged = {**order_body, "related_term_ids": []}
        response = await post(stack, f"/terms/{order_id}/change-check", neighbour, unchanged)
        assert response.status_code == 422, response.text
        # The caller names itself as the owner, which needs no lookup.
        change = {**unchanged, "owner": {"type": "user", "id": neighbour_id}}
        check = await ok(post(stack, f"/terms/{order_id}/change-check", neighbour, change))
        assert "related_terms_changed" not in check["reason_codes"]
        proposed = await ok(post(stack, f"/terms/{order_id}/proposals", neighbour, change), 201)
        assert secret["id"] not in json.dumps(proposed)
        stored = sql(
            stack.contracts_db_url,
            "SELECT related_term_ids::text[] AS ids FROM glossary_term_version WHERE id = %s",
            proposed["proposal"]["id"],
        )
        assert stored == [{"ids": [secret["id"]]}]

        # A successor the caller cannot see is not named in the history.
        await ok(post(stack, f"/proposals/{proposed['proposal']['id']}/approve", steward))
        await ok(
            post(
                stack,
                f"/terms/{order_id}/deprecate",
                steward,
                {"replaced_by_term_id": secret["id"]},
            )
        )
        history = await ok(get(stack, f"/terms/{order_id}/history", neighbour))
        assert secret["id"] not in json.dumps(history)
        history = await ok(get(stack, f"/terms/{order_id}/history", steward))
        assert secret["id"] in json.dumps(history)
