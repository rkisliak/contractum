"""Near-duplicate warnings: ``GET /api/v1/glossary/similar`` for the term form and the review page.

The answer lists at most five terms the caller may see in the folder's chain (the folder, the
folders above it and the visible folders below it) whose name or a synonym equals or resembles the
name, exact matches first. Each row says why (``same_name``, ``synonym_of``, ``similar_to``) and
whether approval would refuse the name (``blocking``: an exact match with an approved term). A
hidden term never appears, a sibling folder's term is outside the chain, and an unknown or
unreadable folder is the same 404.
"""

from __future__ import annotations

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
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": "A business term used in the tests.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }
    body.update(overrides)
    return body


async def admin_id(stack: Any) -> str:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    return str(me.json()["principal_id"])


async def propose(stack: Any, folder: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
    response = await stack.client.post(
        f"{GLOSSARY}/folders/{folder}/terms", headers=bearer(token), json=body
    )
    assert response.status_code == 201, response.text
    term: dict[str, Any] = response.json()
    return term


async def approved(
    stack: Any, folder: str, proposer: str, approver: str, body: dict[str, Any]
) -> str:
    term = await propose(stack, folder, proposer, body)
    response = await stack.client.post(
        f"{GLOSSARY}/proposals/{term['proposal']['id']}/approve", headers=bearer(approver)
    )
    assert response.status_code == 200, response.text
    term_id: str = term["id"]
    return term_id


async def similar(stack: Any, token: str | None, **params: str) -> httpx.Response:
    headers = bearer(token) if token is not None else {}
    response: httpx.Response = await stack.client.get(
        f"{GLOSSARY}/similar", headers=headers, params=params
    )
    return response


async def items(stack: Any, token: str, name: str, folder_id: str, **extra: str) -> list[Any]:
    response = await similar(stack, token, name=name, folder_id=folder_id, **extra)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"items"}  # no count, no total
    found: list[Any] = response.json()["items"]
    return found


def by_id(rows: list[Any]) -> dict[str, Any]:
    return {row["id"]: row for row in rows}


def block(stack: Any, folder_id: str) -> None:
    url = stack.identity_db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("UPDATE folder SET block_inheritance = true WHERE id = %s", (folder_id,))


async def test_similar_terms_carry_a_reason_and_a_blocking_flag(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        admin, owner = stack.admin_token, await admin_id(stack)
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        customer = await approved(
            stack, stack.root_id, admin, admin, term_body("Customer ID", owner, synonyms=["Client"])
        )
        number = (
            await propose(stack, chain.team, editor, term_body("Customer Number", editor_id))
        )["id"]

        typo = await items(stack, editor, "custimer id", chain.team)
        assert by_id(typo)[customer] == {
            "id": customer,
            "name": "Customer ID",
            "folder_id": stack.root_id,
            "state": "approved",
            "reason": "similar_to",
            "blocking": False,
        }
        synonym = by_id(await items(stack, editor, "Client", chain.team))[customer]
        assert (synonym["reason"], synonym["blocking"]) == ("synonym_of", True)
        same = await items(stack, editor, "customer_id", chain.team)
        assert same[0]["id"] == customer
        assert (same[0]["reason"], same[0]["blocking"]) == ("same_name", True)

        # Another open proposal warns too, but never blocks: only approval decides.
        pending = by_id(await items(stack, editor, "Customer Nuumber", chain.team))[number]
        assert pending["state"] == "proposed"
        assert (pending["reason"], pending["blocking"]) == ("similar_to", False)
        exact_pending = by_id(await items(stack, editor, "customer number", chain.team))[number]
        assert (exact_pending["reason"], exact_pending["blocking"]) == ("same_name", False)

        # The term being edited is left out.
        edited = await items(stack, editor, "customer number", chain.team, exclude_term_id=number)
        assert number not in by_id(edited)

        # A deprecated term frees its name, so it is no longer a near-duplicate.
        deprecated = await stack.client.post(
            f"{GLOSSARY}/terms/{customer}/deprecate", headers=bearer(admin)
        )
        assert deprecated.status_code == 200, deprecated.text
        assert customer not in by_id(await items(stack, editor, "customer_id", chain.team))


async def test_only_visible_terms_of_the_chain_appear_at_most_five(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        hidden_team = await stack.folder(chain.project, "hidden")
        sibling_org = await stack.folder(stack.root_id, "sibling-org")
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("org-reader")
        insider, insider_id = stack.token("insider")
        stack.grant_sql(author_id, "org_admin", chain.org)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "org_reader", chain.org)
        stack.grant_sql(insider_id, "team_reader", hidden_team)
        stack.grant_sql(author_id, "org_admin", sibling_org)
        stack.grant_sql(steward_id, "data_steward", sibling_org)
        stack.grant_sql(reader_id, "org_reader", sibling_org)

        visible_below = await approved(
            stack, chain.team, author, steward, term_body("Open Ledger", author_id)
        )
        secret = await approved(
            stack, hidden_team, author, steward, term_body("Secret Ledger", author_id)
        )
        sibling = await approved(
            stack, sibling_org, author, steward, term_body("Sibling Ledger", author_id)
        )
        block(stack, hidden_team)

        # A visible term below the folder appears; a hidden one never does, whoever else sees it.
        open_rows = await items(stack, reader, "Open Ledger", chain.org)
        assert open_rows[0]["id"] == visible_below
        assert open_rows[0]["blocking"] is True
        assert secret not in by_id(await items(stack, reader, "Secret Ledger", chain.org))
        assert secret in by_id(await items(stack, insider, "Secret Ledger", hidden_team))
        # A sibling Organization's term is visible to the reader but outside the chain.
        assert sibling not in by_id(await items(stack, reader, "Sibling Ledger", chain.org))
        assert sibling in by_id(await items(stack, reader, "Sibling Ledger", sibling_org))

        # At most five rows, the exact match first.
        exact = await approved(
            stack, chain.team, author, steward, term_body("Account Code", author_id)
        )
        for suffix in "ABCDEF":
            await approved(
                stack, chain.team, author, steward, term_body(f"Account Code {suffix}", author_id)
            )
        rows = await items(stack, reader, "account code", chain.org)
        assert len(rows) == 5
        assert rows[0]["id"] == exact
        assert rows[0]["reason"] == "same_name"
        assert all(row["reason"] == "similar_to" for row in rows[1:])


async def test_names_folders_and_callers_are_checked(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        elsewhere = await stack.chain()
        admin, owner = stack.admin_token, await admin_id(stack)
        editor, editor_id = stack.token("editor")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        await approved(stack, stack.root_id, admin, admin, term_body("Abc", owner))

        # Under three characters there is nothing to compare: an empty list.
        assert await items(stack, editor, "ab", chain.team) == []
        assert await items(stack, editor, "  ab  ", chain.team) == []
        assert await items(stack, editor, "--!", chain.team) == []
        assert [row["name"] for row in await items(stack, editor, "abc", chain.team)] == ["Abc"]

        # Name length, NUL and missing parameters are 422.
        for params in (
            {"name": "x" * 121, "folder_id": chain.team},
            {"name": "a\x00bc", "folder_id": chain.team},
            {"name": "", "folder_id": chain.team},
            {"folder_id": chain.team},
            {"name": "abc"},
            {"name": "abc", "folder_id": "nope"},
            {"name": "abc", "folder_id": chain.team, "exclude_term_id": "nope"},
        ):
            response = await similar(stack, editor, **params)
            assert response.status_code == 422, (params, response.text)
            assert response.json()["type"] == "urn:dc:problem:validation-error"
        assert (
            await similar(stack, editor, name="x" * 120, folder_id=chain.team)
        ).status_code == 200

        # An unknown folder and a folder the caller cannot read answer the same 404.
        unknown = await similar(stack, editor, name="abc", folder_id=UNKNOWN)
        unreadable = await similar(stack, editor, name="abc", folder_id=elsewhere.team)
        for response in (unknown, unreadable):
            assert response.status_code == 404, response.text
            assert response.headers["content-type"] == "application/problem+json"
        strip = ("instance", "request_id")
        assert {k: v for k, v in unknown.json().items() if k not in strip} == {
            k: v for k, v in unreadable.json().items() if k not in strip
        }
        # Anonymous callers are 401.
        anonymous = await similar(stack, None, name="abc", folder_id=chain.team)
        assert anonymous.status_code == 401
