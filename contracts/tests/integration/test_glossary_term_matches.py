"""Editor hints: ``POST /api/v1/glossary/term-matches`` against the real database.

A column matches a term when its normalised name equals one of the term's stored keys (name,
synonym or abbreviation spelling), exactly. Only approved or proposed terms the caller may read
match, and only in the contract's folder or a folder above it: never a sibling, a folder below,
another Organization or a hidden folder. An unknown or unreadable folder is the same 404.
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

GLOSSARY = "/api/v1/glossary"
MATCHES = f"{GLOSSARY}/term-matches"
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


async def approve(stack: Any, version_id: str, approver: str) -> None:
    response = await stack.client.post(
        f"{GLOSSARY}/proposals/{version_id}/approve", headers=bearer(approver)
    )
    assert response.status_code == 200, response.text


async def approved(
    stack: Any, folder: str, proposer: str, approver: str, body: dict[str, Any]
) -> str:
    term = await propose(stack, folder, proposer, body)
    await approve(stack, term["proposal"]["id"], approver)
    term_id: str = term["id"]
    return term_id


async def matches_call(stack: Any, token: str | None, body: Any) -> httpx.Response:
    headers = bearer(token) if token is not None else {}
    response: httpx.Response = await stack.client.post(MATCHES, headers=headers, json=body)
    return response


async def matches(
    stack: Any, token: str, folder_id: str, columns: list[str], **extra: Any
) -> dict[str, Any]:
    response = await matches_call(
        stack, token, {"folder_id": folder_id, "columns": columns, **extra}
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def matched_terms(
    stack: Any, token: str, folder_id: str, columns: list[str]
) -> dict[str, Any]:
    """Column name to the ids of its matched terms."""
    body = await matches(stack, token, folder_id, columns)
    return {row["column"]: [term["id"] for term in row["terms"]] for row in body["columns"]}


def block(stack: Any, folder_id: str) -> None:
    url = stack.identity_db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("UPDATE folder SET block_inheritance = true WHERE id = %s", (folder_id,))


async def test_columns_match_visible_terms_of_the_folder_and_above_only(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        elsewhere = await stack.chain()
        sibling_team = await stack.folder(chain.project, "sibling")
        hidden_team = await stack.folder(chain.project, "hidden")
        admin, owner = stack.admin_token, await admin_id(stack)
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("team-reader")
        org_reader, org_reader_id = stack.token("org-reader")
        for org in (chain.org, elsewhere.org):
            stack.grant_sql(author_id, "org_admin", org)
            stack.grant_sql(steward_id, "data_steward", org)
            stack.grant_sql(org_reader_id, "org_reader", org)
        stack.grant_sql(reader_id, "team_reader", chain.team)

        root_term = await approved(
            stack, stack.root_id, admin, admin, term_body("Customer ID", owner, synonyms=["Client"])
        )
        org_term = await approved(
            stack, chain.org, author, steward, term_body("Order Total", author_id)
        )
        team_term = await approved(
            stack, chain.team, author, steward, term_body("Child Code", author_id)
        )
        sibling = await approved(
            stack, sibling_team, author, steward, term_body("Sibling Code", author_id)
        )
        other = await approved(
            stack, elsewhere.org, author, steward, term_body("Other Code", author_id)
        )
        secret = await approved(
            stack, hidden_team, author, steward, term_body("Secret Code", author_id)
        )
        block(stack, hidden_team)
        columns = [
            "customer_id",
            "CLIENTS",
            "order_total",
            "child_code",
            "sibling_code",
            "other_code",
            "secret_code",
            "no_such_term",
        ]

        # The team folder and every folder above it: ROOT, the Organization and the team itself.
        body = await matches(stack, reader, chain.team, columns)
        assert set(body) == {"columns"}  # no count, no total
        assert {row["column"]: [t["id"] for t in row["terms"]] for row in body["columns"]} == {
            "customer_id": [root_term],
            "CLIENTS": [root_term],
            "order_total": [org_term],
            "child_code": [team_term],
        }
        first = body["columns"][0]
        assert first["more"] is False
        assert first["terms"][0] == {
            "id": root_term,
            "name": "Customer ID",
            "state": "approved",
            "major": 1,
            "matched_on": "name",
            "meaning_preview": "A business term used in the tests.",
            "logical_type": "string",
            "classification": "internal",
        }
        assert body["columns"][1]["terms"][0]["matched_on"] == "synonym"

        # A term below the folder is outside the chain, though the reader sees it.
        assert team_term not in str(await matched_terms(stack, org_reader, chain.project, columns))
        assert (await matched_terms(stack, org_reader, chain.team, ["child_code"])) == {
            "child_code": [team_term]
        }
        # A sibling's or another Organization's term never matches here, but does in its own chain.
        assert (await matched_terms(stack, org_reader, sibling_team, ["sibling_code"])) == {
            "sibling_code": [sibling]
        }
        assert (await matched_terms(stack, org_reader, elsewhere.team, ["other_code"])) == {
            "other_code": [other]
        }
        # A hidden folder is unreadable even for the Organization reader: the 404.
        hidden = await matches_call(
            stack, org_reader, {"folder_id": hidden_team, "columns": ["secret_code"]}
        )
        assert hidden.status_code == 404, hidden.text
        assert secret not in str(await matched_terms(stack, org_reader, chain.project, columns))


async def test_proposals_match_for_proposal_readers_and_abbreviations_use_the_org_list(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        admin = stack.admin_token
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)

        proposed = (
            await propose(stack, chain.team, editor, term_body("Invoice Number", editor_id))
        )["id"]
        # The editor reads proposals in the team folder; a read-approved reader does not.
        editor_view = await matches(stack, editor, chain.team, ["invoice_number"])
        assert [t["id"] for t in editor_view["columns"][0]["terms"]] == [proposed]
        assert editor_view["columns"][0]["terms"][0]["state"] == "proposed"
        assert (await matches(stack, reader, chain.team, ["invoice_number"])) == {"columns": []}

        # The Organization's own short form spells the term's keys, so "rmt_date" matches.
        added = await stack.client.post(
            f"{GLOSSARY}/organizations/{chain.org}/abbreviations",
            headers=bearer(admin),
            json={"abbr": "rmt", "expansion": "remittance"},
        )
        assert added.status_code == 201, added.text
        remittance = await approved(
            stack, chain.team, editor, steward, term_body("Remittance Date", editor_id)
        )
        found = await matches(stack, reader, chain.team, ["rmt_date", "remittance_dates"])
        by_column = {row["column"]: row["terms"] for row in found["columns"]}
        assert [t["id"] for t in by_column["rmt_date"]] == [remittance]
        assert by_column["rmt_date"][0]["matched_on"] == "abbreviation"
        assert by_column["remittance_dates"][0]["matched_on"] == "name"


async def test_folders_callers_and_bodies_are_checked(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        elsewhere = await stack.chain()
        editor, editor_id = stack.token("editor")
        stack.grant_sql(editor_id, "team_editor", chain.team)

        # An unknown folder and a folder the caller cannot read answer the same 404.
        unknown = await matches_call(stack, editor, {"folder_id": UNKNOWN, "columns": ["a"]})
        unreadable = await matches_call(
            stack, editor, {"folder_id": elsewhere.team, "columns": ["a"]}
        )
        for response in (unknown, unreadable):
            assert response.status_code == 404, response.text
            assert response.headers["content-type"] == "application/problem+json"
        strip = ("instance", "request_id")
        assert {k: v for k, v in unknown.json().items() if k not in strip} == {
            k: v for k, v in unreadable.json().items() if k not in strip
        }

        # Caps are explicit: more is a 422, never a silent cut.
        for body in (
            {"folder_id": chain.team, "columns": ["c"] * 1001},
            {"folder_id": chain.team, "columns": ["c" * 513]},
            {"folder_id": chain.team, "columns": ["a\x00b"]},
            {"folder_id": chain.team, "columns": ["a"], "extra": 1},
            {"columns": ["a"]},
        ):
            response = await matches_call(stack, editor, body)
            assert response.status_code == 422, response.text
            assert response.json()["type"] == "urn:dc:problem:validation-error"
        assert (
            await matches_call(stack, editor, {"folder_id": chain.team, "columns": ["c"] * 1000})
        ).status_code == 200

        # Anonymous callers are 401.
        anonymous = await matches_call(stack, None, {"folder_id": chain.team, "columns": ["a"]})
        assert anonymous.status_code == 401
