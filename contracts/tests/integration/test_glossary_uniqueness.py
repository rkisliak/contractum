"""One folder chain holds one approved term per normalised name or synonym.

A folder chain is a folder, every folder above it and every folder below it. Approval refuses a
term whose name or a synonym equals the name or a synonym of an approved term anywhere in the
chain, whatever the approver may see, with 409 ``term-name-taken``; sibling folders may reuse a
name. The answer names the conflicting term (and its folder) only for an approver who may see it;
otherwise its detail is a fixed text and nothing else differs. A proposal, a change (a rename
included) and a term proposed again are refused at once for a conflict the proposer may see; a
hidden one is left to the approval. Abbreviation spellings never reserve a name, and a deprecated
term frees its name and synonyms.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import psycopg
import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
GENERIC_DETAIL = (
    "An approved term in the same folder chain already uses this name or one of these synonyms. "
    "Choose another name, or propose a change to that term."
)
ROUNDS = 3


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": "The identifier a customer is known by.",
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


async def propose(stack: Any, folder: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
    response = await post(stack, f"/folders/{folder}/terms", token, body)
    assert response.status_code == 201, response.text
    term: dict[str, Any] = response.json()
    return term


async def approve(stack: Any, proposal_id: str, token: str) -> httpx.Response:
    return await post(stack, f"/proposals/{proposal_id}/approve", token)


async def approved(
    stack: Any, folder: str, proposer: str, approver: str, body: dict[str, Any]
) -> str:
    term = await propose(stack, folder, proposer, body)
    response = await approve(stack, term["proposal"]["id"], approver)
    assert response.status_code == 200, response.text
    term_id: str = term["id"]
    return term_id


async def admin_id(stack: Any) -> str:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    return str(me.json()["principal_id"])


def assert_taken(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 409, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == "urn:dc:problem:term-name-taken"
    assert body["title"] == "Conflict"
    return body


def assert_named(response: httpx.Response, term_id: str, name: str, folder_id: str) -> None:
    body = assert_taken(response)
    assert body["conflicting_term"] == {"id": term_id, "name": name, "folder_id": folder_id}
    assert f'"{name}"' in body["detail"]


def assert_generic(response: httpx.Response) -> None:
    body = assert_taken(response)
    assert body["detail"] == GENERIC_DETAIL
    assert "conflicting_term" not in body


def version_state(stack: Any, sql: Sql, version_id: str) -> str:
    rows = sql(
        stack.contracts_db_url,
        "SELECT state FROM glossary_term_version WHERE id = %s",
        version_id,
    )
    state: str = rows[0]["state"]
    return state


def outbox_count(stack: Any, sql: Sql) -> int:
    count: int = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]
    return count


def block(stack: Any, folder_id: str) -> None:
    url = stack.identity_db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("UPDATE folder SET block_inheritance = true WHERE id = %s", (folder_id,))


async def test_one_chain_holds_one_approved_name_and_siblings_may_reuse_it(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()  # Organization -> payments (Project) -> ledger (Team)
        marketing = await stack.folder(chain.org, "marketing")
        admin, admin_owner = stack.admin_token, await admin_id(stack)
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(author_id, "org_admin", chain.org)
        stack.grant_sql(steward_id, "data_steward", chain.org)

        # Every proposal exists before the conflicting approvals, so only approval can refuse.
        payments = await propose(stack, chain.project, author, term_body("Customer ID", author_id))
        invoice = await propose(stack, chain.project, author, term_body("Invoice No", author_id))
        sibling = await propose(stack, marketing, author, term_body("Invoice No", author_id))
        ledger = await propose(stack, chain.team, author, term_body("invoice_no", author_id))
        root = await propose(stack, stack.root_id, admin, term_body("customer_id", admin_owner))
        assert (await approve(stack, root["proposal"]["id"], admin)).status_code == 200

        # An approved term above: the approval is refused and writes nothing.
        events = outbox_count(stack, sql)
        refused = await approve(stack, payments["proposal"]["id"], steward)
        assert_named(refused, root["id"], "customer_id", stack.root_id)
        assert version_state(stack, sql, payments["proposal"]["id"]) == "proposed"
        assert outbox_count(stack, sql) == events

        # An approved term below refuses the folder above it, but not a sibling folder.
        assert (await approve(stack, ledger["proposal"]["id"], steward)).status_code == 200
        assert_named(
            await approve(stack, invoice["proposal"]["id"], steward),
            ledger["id"],
            "invoice_no",
            chain.team,
        )
        assert (await approve(stack, sibling["proposal"]["id"], steward)).status_code == 200

        # A deprecated term frees its name: the refused proposal is approved now.
        deprecated = await post(stack, f"/terms/{root['id']}/deprecate", admin)
        assert deprecated.status_code == 200, deprecated.text
        approved_now = await approve(stack, payments["proposal"]["id"], steward)
        assert approved_now.status_code == 200, approved_now.text
        assert approved_now.json()["state"] == "approved"


async def test_synonyms_count_both_ways_and_abbreviations_never_reserve_a_name(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(author_id, "org_admin", chain.org)
        stack.grant_sql(steward_id, "data_steward", chain.org)

        by_name = await propose(stack, chain.team, author, term_body("client_id", author_id))
        by_synonym = await propose(
            stack,
            chain.team,
            author,
            term_body("Account Key", author_id, synonyms=["Customer-ID"]),
        )
        abbreviated = await propose(stack, chain.team, author, term_body("Cust ID", author_id))
        org_term = await approved(
            stack,
            chain.org,
            author,
            steward,
            term_body("Customer ID", author_id, synonyms=["Client ID"]),
        )

        # A name equal to an approved synonym, and a synonym equal to an approved name.
        assert_named(
            await approve(stack, by_name["proposal"]["id"], steward),
            org_term,
            "Customer ID",
            chain.org,
        )
        assert_named(
            await approve(stack, by_synonym["proposal"]["id"], steward),
            org_term,
            "Customer ID",
            chain.org,
        )
        assert version_state(stack, sql, by_synonym["proposal"]["id"]) == "proposed"
        # "Cust ID" is only an abbreviation spelling of "Customer ID": it reserves nothing.
        assert (await approve(stack, abbreviated["proposal"]["id"], steward)).status_code == 200


async def test_the_conflict_is_named_only_for_an_approver_who_may_see_it(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        author, author_id = stack.token("author")
        team_editor, team_editor_id = stack.token("team-editor")
        team_steward, team_steward_id = stack.token("team-steward")
        blind, blind_id = stack.token("blind-steward")
        seeing, seeing_id = stack.token("seeing-steward")
        stack.grant_sql(author_id, "org_admin", chain.org)
        stack.grant_sql(team_editor_id, "team_editor", chain.team)
        stack.grant_sql(team_steward_id, "data_steward", chain.team)
        stack.grant_sql(blind_id, "data_steward", chain.org)
        stack.grant_sql(seeing_id, "data_steward", chain.org)
        stack.grant_sql(seeing_id, "data_steward", chain.team)

        org_proposal = await propose(stack, chain.org, author, term_body("Ledger Code", author_id))
        team_term = await approved(
            stack, chain.team, team_editor, team_steward, term_body("Ledger Code", team_editor_id)
        )
        # The Team now blocks inheritance: grants at the Organization no longer reach it, so the
        # blind steward and the author cannot see the Team's term; a grant at the Team still can.
        block(stack, chain.team)
        hidden = await stack.client.get(f"{GLOSSARY}/terms/{team_term}", headers=bearer(blind))
        assert hidden.status_code == 404

        events = outbox_count(stack, sql)
        generic = await approve(stack, org_proposal["proposal"]["id"], blind)
        assert_generic(generic)
        assert "Ledger Code" not in generic.text
        named = await approve(stack, org_proposal["proposal"]["id"], seeing)
        assert_named(named, team_term, "Ledger Code", chain.team)
        assert outbox_count(stack, sql) == events
        # Apart from naming the term, the two answers are the same problem.
        generic_body, named_body = generic.json(), named.json()
        for key in ("type", "title", "status"):
            assert generic_body[key] == named_body[key]
        assert set(named_body) - set(generic_body) == {"conflicting_term"}

        # At propose time a hidden conflict is not reported (approval refuses it later) ...
        again = await post(
            stack, f"/folders/{chain.org}/terms", author, term_body("ledger_code", author_id)
        )
        assert again.status_code == 201, again.text
        # ... and a visible one is refused at once, named, with nothing written.
        events = outbox_count(stack, sql)
        refused = await post(
            stack,
            f"/folders/{chain.team}/terms",
            team_editor,
            term_body("LedgerCode", team_editor_id),
        )
        assert_named(refused, team_term, "Ledger Code", chain.team)
        assert outbox_count(stack, sql) == events
        rows = sql(
            stack.contracts_db_url,
            "SELECT count(*) AS n FROM glossary_term WHERE name = 'LedgerCode'",
        )
        assert rows[0]["n"] == 0


async def test_proposals_changes_and_renames_are_checked_against_visible_terms(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        admin, admin_owner = stack.admin_token, await admin_id(stack)
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        root_term = await approved(
            stack, stack.root_id, admin, admin, term_body("Order Number", admin_owner)
        )

        # A new proposal colliding with a visible approved term above is refused at once.
        assert_named(
            await post(
                stack, f"/folders/{chain.team}/terms", editor, term_body("order_number", editor_id)
            ),
            root_term,
            "Order Number",
            stack.root_id,
        )
        basket = await approved(stack, chain.team, editor, steward, term_body("Basket", editor_id))
        changes = f"/terms/{basket}/proposals"

        # A rename onto a visible approved name is refused at propose time.
        assert_named(
            await post(stack, changes, editor, term_body("Order Number", editor_id)),
            root_term,
            "Order Number",
            stack.root_id,
        )
        # A new synonym is checked the same way.
        assert_named(
            await post(
                stack, changes, editor, term_body("Basket", editor_id, synonyms=["ORDER_NUMBER"])
            ),
            root_term,
            "Order Number",
            stack.root_id,
        )
        # The term never conflicts with itself: a change keeping its name is proposed and approved.
        change = await post(
            stack, changes, editor, term_body("Basket", editor_id, meaning="A shopping basket.")
        )
        assert change.status_code == 201, change.text
        approved_change = await approve(stack, change.json()["proposal"]["id"], steward)
        assert approved_change.status_code == 200, approved_change.text

        # A rename that was free when proposed is checked again at approval.
        rename = await post(stack, changes, editor, term_body("Purchase Number", editor_id))
        assert rename.status_code == 201, rename.text
        purchase = await approved(
            stack, stack.root_id, admin, admin, term_body("Purchase Number", admin_owner)
        )
        assert_named(
            await approve(stack, rename.json()["proposal"]["id"], steward),
            purchase,
            "Purchase Number",
            stack.root_id,
        )
        assert version_state(stack, sql, rename.json()["proposal"]["id"]) == "proposed"

        # A rejected term proposed again is checked too.
        cart = await propose(stack, chain.team, editor, term_body("Cart Total", editor_id))
        rejected = await post(
            stack, f"/proposals/{cart['proposal']['id']}/reject", steward, {"reason": "Later."}
        )
        assert rejected.status_code == 200, rejected.text
        cart_root = await approved(
            stack, stack.root_id, admin, admin, term_body("Cart Total", admin_owner)
        )
        assert_named(
            await post(
                stack, f"/terms/{cart['id']}/proposals", editor, term_body("cart total", editor_id)
            ),
            cart_root,
            "Cart Total",
            stack.root_id,
        )


async def test_simultaneous_approvals_of_one_name_in_one_chain_let_exactly_one_through(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(author_id, "org_admin", chain.org)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        for round_no in range(ROUNDS):
            name = f"Shared Key {round_no}"
            upper = await propose(stack, chain.org, author, term_body(name, author_id))
            lower = await propose(stack, chain.team, author, term_body(name.upper(), author_id))
            answers = await asyncio.gather(
                approve(stack, upper["proposal"]["id"], steward),
                approve(stack, lower["proposal"]["id"], steward),
            )
            statuses = sorted(answer.status_code for answer in answers)
            assert statuses == [200, 409], [answer.text for answer in answers]
            for answer in answers:
                if answer.status_code == 409:
                    assert_taken(answer)
            rows = sql(
                stack.contracts_db_url,
                "SELECT count(*) AS n FROM glossary_term WHERE state = 'approved' "
                "AND name_key = %s",
                name.lower(),
            )
            assert rows[0]["n"] == 1
