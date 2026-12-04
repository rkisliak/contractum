"""Glossary list and search: matching, filters, letters, cursors and trimming (GLOS-06, GLOS-11).

``GET /api/v1/glossary/terms`` finds a term by its name with typos, by a synonym, by an
abbreviation spelling and by its meaning, and says which synonym or abbreviation matched. Pages
are keyset pages without a total; ``letters`` are the first letters of every visible term under
the same filters. A caller who can see nothing gets an empty page without any query, and an
identity outage is 503.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import event

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
LONG_MEANING = "The calendar day the order was placed. " * 8  # about 300 characters


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner: dict[str, str], **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": f"The meaning of {name}.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": owner,
    }
    body.update(overrides)
    return body


async def admin_owner(stack: Any) -> dict[str, str]:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    return {"type": "user", "id": str(me.json()["principal_id"])}


async def create(
    stack: Any, folder: str, body: dict[str, Any], *, approve: bool = True
) -> dict[str, Any]:
    """Propose as the Global admin and, unless told otherwise, approve (a flagged self-approval)."""
    proposed = await stack.client.post(
        f"{GLOSSARY}/folders/{folder}/terms", json=body, headers=bearer(stack.admin_token)
    )
    assert proposed.status_code == 201, proposed.text
    term: dict[str, Any] = proposed.json()
    if approve:
        approved = await stack.client.post(
            f"{GLOSSARY}/proposals/{term['proposal']['id']}/approve",
            headers=bearer(stack.admin_token),
        )
        assert approved.status_code == 200, approved.text
        term = approved.json()
    return term


async def listing(stack: Any, token: str, **params: Any) -> httpx.Response:
    response: httpx.Response = await stack.client.get(
        f"{GLOSSARY}/terms", params=params, headers=bearer(token)
    )
    return response


async def page(stack: Any, token: str, **params: Any) -> dict[str, Any]:
    response = await listing(stack, token, **params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert set(body) == {"items", "next_cursor", "letters"}
    return body


async def names(stack: Any, token: str, **params: Any) -> list[str]:
    return [item["name"] for item in (await page(stack, token, **params))["items"]]


async def every_page(stack: Any, token: str, **params: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor = None
    while True:
        body = await page(stack, token, **params, **({"cursor": cursor} if cursor else {}))
        items.extend(body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            return items


def assert_422(response: httpx.Response, pointer: str) -> None:
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["type"] == "urn:dc:problem:validation-error"
    assert pointer in [error["pointer"] for error in body["errors"]]


@contextmanager
def glossary_statements(stack: Any) -> Iterator[list[str]]:
    """Every SQL statement the contracts app sends that reads a glossary table."""
    engine = stack.contracts_app.state.session_factory.kw["bind"].sync_engine
    seen: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if "glossary_term" in statement:
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def key_rows(stack: Any, sql: Sql, term_id: str) -> list[dict[str, Any]]:
    return sql(
        stack.contracts_db_url,
        "SELECT id, version_id, kind, key, display FROM glossary_term_key WHERE term_id = %s "
        "ORDER BY kind, key",
        term_id,
    )


async def test_key_rows_follow_the_head_version(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        owner = await admin_owner(stack)
        body = term_body("Customer ID", owner, synonyms=["Client"])
        proposed = await create(stack, chain.team, body, approve=False)
        term_id, proposal_id = proposed["id"], proposed["proposal"]["id"]

        # A never-approved term is searchable by its proposal.
        before = key_rows(stack, sql, term_id)
        assert {r["version_id"] for r in before} == {uuid.UUID(proposal_id)}
        found = {(r["kind"], r["key"], r["display"]) for r in before}
        assert ("name", "customer id", "Customer ID") in found
        assert ("synonym", "client", "Client") in found
        assert ("abbreviation", "cust id", "cust id") in found
        assert ("abbreviation", "customer identifier", "customer identifier") in found

        # The approval rebuilds the rows in its own transaction: new rows, the approved version.
        approved = await stack.client.post(
            f"{GLOSSARY}/proposals/{proposal_id}/approve", headers=bearer(stack.admin_token)
        )
        assert approved.status_code == 200, approved.text
        after = key_rows(stack, sql, term_id)
        assert {r["id"] for r in after}.isdisjoint({r["id"] for r in before})
        assert {(r["kind"], r["key"], r["display"]) for r in after} == found
        current = approved.json()["current_version"]["id"]
        assert {str(r["version_id"]) for r in after} == {current}


async def test_search_finds_names_with_typos_synonyms_abbreviations_and_meanings(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        owner = await admin_owner(stack)
        reader, reader_id = stack.token("reader")
        stack.grant_sql(reader_id, "team_reader", chain.team)
        meaning = "The identifier a customer keeps in every system."
        customer = await create(
            stack,
            chain.team,
            term_body("Customer ID", owner, synonyms=["Client"], meaning=meaning, pii=True),
        )
        holder = await create(
            stack,
            chain.team,
            term_body(
                "Account Holder", owner, meaning="The person who holds an account for customers."
            ),
        )
        await create(stack, chain.team, term_body("Order Date", owner, meaning=LONG_MEANING))
        await create(stack, chain.team, term_body("A_B Code", owner))

        # A typo in the name still finds it; a name match carries no "matched".
        typo = (await page(stack, reader, q="custimer"))["items"]
        assert typo[0]["id"] == customer["id"]
        assert typo[0]["matched"] is None
        # The built-in abbreviations: "cust id" is a spelling of "customer id".
        short = (await page(stack, reader, q="cust id"))["items"]
        assert short[0]["id"] == customer["id"]
        assert short[0]["matched"] == {"kind": "abbreviation", "value": "cust id"}
        # A synonym, reported with the synonym as written.
        client = (await page(stack, reader, q="client"))["items"]
        assert client[0]["id"] == customer["id"]
        assert client[0]["matched"] == {"kind": "synonym", "value": "Client"}
        # The meaning, through the English text search ("customers" is "customer").
        by_meaning = {i["id"]: i for i in (await page(stack, reader, q="customers"))["items"]}
        assert holder["id"] in by_meaning
        assert customer["id"] in by_meaning
        assert by_meaning[holder["id"]]["matched"] is None
        # Nothing similar is nothing.
        assert await names(stack, reader, q="zzzzqqqq") == []

        # One or two characters match names by prefix; "%" and "_" are literal.
        assert await names(stack, reader, q="cu") == ["Customer ID"]
        assert await names(stack, reader, q=" a") == ["A_B Code", "Account Holder"]
        assert await names(stack, reader, q="A_") == ["A_B Code"]
        assert await names(stack, reader, q="%") == []
        assert await names(stack, reader, q="_") == []
        assert_422(await listing(stack, reader, q="x" * 201), "/query/q")
        nul = await listing(stack, reader, q="a\x00b")
        assert nul.status_code == 422, nul.text

        # The list item: the head version's summary with a meaning preview.
        order = next(i for i in (await page(stack, reader))["items"] if i["name"] == "Order Date")
        assert order["meaning_preview"] == LONG_MEANING[:200]
        assert order["state"] == "approved"
        assert order["overdue"] is False
        assert order["folder_id"] == chain.team
        assert order["logical_type"] == "string"
        assert order["organization_id"] == chain.org
        # A company-wide term at ROOT has no Organization: a reader knows it by that alone.
        await create(stack, stack.root_id, term_body("Region Code", owner))
        region = next(i for i in (await page(stack, reader))["items"] if i["name"] == "Region Code")
        assert region["folder_id"] == stack.root_id
        assert region["organization_id"] is None
        assert set(order) == {
            "id",
            "name",
            "meaning_preview",
            "logical_type",
            "format",
            "classification",
            "pii",
            "state",
            "review_by",
            "overdue",
            "folder_id",
            "organization_id",
            "matched",
        }
        # A review date before today (UTC) makes the term overdue.
        yesterday = datetime.now(UTC).date() - timedelta(days=1)
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_term SET review_by = %s WHERE id = %s RETURNING id",
            yesterday,
            customer["id"],
        )
        overdue = (await page(stack, reader, q="cust id"))["items"][0]
        assert overdue["overdue"] is True
        assert overdue["review_by"] == yesterday.isoformat()


async def test_filters_letters_and_trimming(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.team_in_org(chain.org, "sib")
        owner = await admin_owner(stack)
        group = await stack.local_group(chain.org, "data-owners")
        reader, reader_id = stack.token("reader")
        steward, steward_id = stack.token("steward")
        outsider, _ = stack.token("outsider")
        stack.grant_sql(reader_id, "team_reader", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)

        await create(stack, chain.team, term_body("Customer ID", owner, pii=True))
        await create(stack, chain.team, term_body("Order Date", owner, classification="public"))
        await create(stack, chain.team, term_body("1st Party Flag", owner))
        await create(
            stack,
            chain.team,
            term_body("Group Owned", {"type": "local_group", "id": group}),
        )
        org_term = await create(stack, chain.org, term_body("Company Code", owner))
        await create(stack, sibling, term_body("Sibling Secret", owner))
        await create(stack, chain.team, term_body("Cart Total", owner), approve=False)
        old = await create(stack, chain.team, term_body("Legacy Key", owner))
        dropped = await create(stack, chain.team, term_body("Dropped Idea", owner), approve=False)
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_term SET state = 'deprecated' WHERE id = %s RETURNING id",
            old["id"],
        )
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_term SET state = 'rejected' WHERE id = %s RETURNING id",
            dropped["id"],
        )

        # A Team reader: its Team's approved terms and the Organization's (an ancestor), by name,
        # never the sibling Team's and never a proposal.
        reader_names = [
            "1st Party Flag",
            "Company Code",
            "Customer ID",
            "Group Owned",
            "Order Date",
        ]
        first = await page(stack, reader)
        assert [i["name"] for i in first["items"]] == reader_names
        assert first["next_cursor"] is None
        assert first["letters"] == ["#", "C", "G", "O"]
        assert await names(stack, reader, state="deprecated") == ["Legacy Key"]
        assert await names(stack, reader, state="proposed") == []
        assert await names(stack, reader, state="rejected") == []
        assert "Sibling Secret" not in await names(stack, reader, state="any")
        assert await names(stack, reader, q="sibling secret") == []

        # The steward of the Organization reads proposals and rejected terms too.
        assert await names(stack, steward, state="proposed") == ["Cart Total"]
        assert await names(stack, steward, state="rejected") == ["Dropped Idea"]
        every = await names(stack, steward, state="any", limit=100)
        assert {"Cart Total", "Dropped Idea", "Legacy Key", "Sibling Secret"} <= set(every)

        # Filters combine with AND; the letters follow every filter except the letter.
        assert await names(stack, reader, classification="public") == ["Order Date"]
        assert await names(stack, reader, pii="true") == ["Customer ID"]
        assert await names(stack, reader, folder_id=chain.org) == ["Company Code"]
        assert await names(stack, reader, owner_type="local_group", owner_id=group) == [
            "Group Owned"
        ]
        assert_422(await listing(stack, reader, owner_type="local_group"), "/query/owner_id")
        assert_422(await listing(stack, reader, owner_id=group), "/query/owner_type")
        lettered = await page(stack, reader, letter="C")
        assert [i["name"] for i in lettered["items"]] == ["Company Code", "Customer ID"]
        assert lettered["letters"] == ["#", "C", "G", "O"]
        assert await names(stack, reader, letter="#") == ["1st Party Flag"]
        assert await names(stack, reader, letter="C", pii="false") == ["Company Code"]
        assert (await page(stack, reader, pii="false"))["letters"] == ["#", "C", "G", "O"]
        assert (await page(stack, reader, classification="public"))["letters"] == ["O"]
        assert (await page(stack, reader, q="cust id"))["letters"] == ["C"]
        for bad in ({"letter": "c"}, {"letter": "AB"}, {"state": "draft"}, {"pii": "maybe"}):
            assert (await listing(stack, reader, **bad)).status_code == 422, bad
        assert (await listing(stack, reader, limit=0)).status_code == 422
        assert (await listing(stack, reader, limit=101)).status_code == 422
        assert org_term["state"] == "approved"

        # Nothing visible: an empty page, and not a single glossary statement was sent.
        with glossary_statements(stack) as statements:
            empty = await page(stack, outsider, q="customer", state="any")
            assert await names(stack, reader, state="proposed") == []
        assert empty == {"items": [], "next_cursor": None, "letters": []}
        assert statements == []

        # An identity outage is 503, never an unfiltered page.
        stack.identity_link.down = True
        try:
            down = await listing(stack, reader)
        finally:
            stack.identity_link.down = False
        assert down.status_code == 503, down.text
        assert down.json()["type"] == "urn:dc:problem:service-unavailable"


def tamper(cursor: str) -> str:
    raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
    changed = raw[:-1] + (b"x" if raw[-1:] != b"x" else b"y")
    return base64.urlsafe_b64encode(changed).decode().rstrip("=") + "A"


async def test_pages_neither_repeat_nor_skip_rows_across_inserts(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        owner = await admin_owner(stack)
        reader, reader_id = stack.token("reader")
        stack.grant_sql(reader_id, "team_reader", chain.team)
        original = ["Bravo Date", "Charlie Date", "Delta Date", "Echo Date", "Foxtrot Date"]
        for name in original:
            await create(stack, chain.team, term_body(name, owner))

        for params in ({}, {"q": "date"}):
            first = await page(stack, reader, limit=2, **params)
            assert len(first["items"]) == 2
            assert first["next_cursor"]
            cursor = first["next_cursor"]
            prefix = "r:" if params else "n:"
            decoded = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
            assert decoded.startswith(prefix)
            # Terms added before the cursor never appear later; those after it appear once.
            await create(stack, chain.team, term_body(f"Alpha Date {len(params)}", owner))
            await create(stack, chain.team, term_body(f"Zulu Date {len(params)}", owner))
            seen = [i["name"] for i in first["items"]]
            while cursor:
                body = await page(stack, reader, limit=2, cursor=cursor, **params)
                seen.extend(i["name"] for i in body["items"])
                cursor = body["next_cursor"]
            assert len(seen) == len(set(seen)), seen
            assert set(original) <= set(seen)
            assert f"Zulu Date {len(params)}" in seen

        # Name order is by the normalised name, then the id.
        everything = [i["name"] for i in await every_page(stack, reader, limit=3)]
        assert everything == sorted(everything, key=str.lower)

        # A tampered cursor, a cursor of the other order and garbage are 422.
        name_cursor = (await page(stack, reader, limit=1))["next_cursor"]
        rank_cursor = (await page(stack, reader, limit=1, q="date"))["next_cursor"]
        for params in (
            {"cursor": tamper(name_cursor)},
            {"cursor": name_cursor, "q": "date"},
            {"cursor": rank_cursor},
            {"cursor": "not a cursor"},
            {"cursor": tamper(rank_cursor), "q": "date"},
        ):
            assert_422(await listing(stack, reader, limit=1, **params), "/query/cursor")
