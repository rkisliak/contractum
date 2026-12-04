"""The impact preview of a glossary proposal (IMPC-02, D-R9, T-22-20, T-22-23).

``GET /api/v1/glossary/proposals/{version_id}/impact`` pages through the Latest contracts the
approver may read in the term's folder and below. A breaking proposal lists the columns bound to
the current major; a proposal that adds a name or synonym lists the unbound, not opted-out
columns that would newly match it (a reserved name such as ``status`` only in its qualified
form). A contract the approver may not read is never listed and nothing counts it. Paging visits
every visible candidate exactly once.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import psycopg
import pytest
from dc_auth.authorizer import FolderScope
from dc_contracts.glossary.impact_preview import impact_page
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermVersion
from dc_contracts.search import decode_cursor
from dc_core.db import make_async_engine, make_session_factory
from sqlalchemy import select

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
GLOSSARY = "/api/v1/glossary"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def post(stack: Any, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(stack.admin_token), json=body or {}
    )
    assert response.status_code in (200, 201), response.text
    answer: dict[str, Any] = response.json()
    return answer


async def approved_term(stack: Any, folder: str, name: str) -> tuple[str, dict[str, Any]]:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    body = {
        "name": name,
        "meaning": "The number of orders.",
        "logical_type": "integer",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": str(me.json()["principal_id"])},
    }
    term = await post(stack, f"/folders/{folder}/terms", body)
    await post(stack, f"/proposals/{term['proposal']['id']}/approve")
    return str(term["id"]), body


def orders_yaml(term: str, *, object_name: str = "orders") -> bytes:
    """Columns: one bound to the term, one plain match, one opted out, a reserved name, a
    bound column that would match, and an unrelated one."""
    url = f"https://dc.example/api/v1/glossary/terms/{term}/versions/1"
    return (
        "apiVersion: v3.2.0\nkind: DataContract\n"
        f'id: urn:dc:impact:{uuid.uuid4().hex}\nversion: "1.0.0"\nstatus: active\n'
        f"name: Orders\nschema:\n  - name: {object_name}\n    properties:\n"
        "      - name: orders_total\n        logicalType: integer\n"
        "        authoritativeDefinitions:\n"
        f"          - type: glossary\n            url: {url}\n"
        "      - name: order_quantity\n        logicalType: integer\n"
        "      - name: OrderQuantities\n        logicalType: integer\n"
        "        customProperties:\n"
        "          - property: glossaryBinding\n            value: intentionallyUnbound\n"
        "      - name: status\n        logicalType: string\n"
        "      - name: orderQuantity\n        logicalType: integer\n"
        "        authoritativeDefinitions:\n"
        f"          - type: glossary\n            url: {url}\n"
        "      - name: notes\n        logicalType: string\n"
    ).encode()


async def published(stack: Any, folder: str, body: bytes) -> str:
    contract, draft, etag = await stack.create_contract(folder, body)
    answer = await stack.publish(contract, draft, etag)
    assert answer.status_code == 201, answer.text
    return str(contract)


def block(stack: Any, folder_id: str) -> None:
    url = stack.identity_db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("UPDATE folder SET block_inheritance = true WHERE id = %s", (folder_id,))


async def impact(stack: Any, token: str, proposal: str) -> list[dict[str, Any]]:
    """Every page of the preview as the given caller."""
    pages: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params = {"cursor": cursor} if cursor else {}
        answer = await stack.client.get(
            f"{GLOSSARY}/proposals/{proposal}/impact", params=params, headers=bearer(token)
        )
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert set(body) == {"bound", "new_matches", "next_cursor"}, "no total or count"
        pages.append(body)
        cursor = body["next_cursor"]
        if cursor is None:
            return pages


async def test_a_breaking_proposal_lists_only_the_visible_bound_contracts(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        hidden_team = await stack.team_in_org(chain.org, "hidden")
        other = await stack.chain()
        term, body = await approved_term(stack, chain.org, "Order Quantity")
        seen = await published(stack, chain.team, orders_yaml(term))
        hidden = await published(stack, hidden_team, orders_yaml(term))
        await published(stack, other.team, orders_yaml(term))  # outside the term's subtree
        block(stack, hidden_team)
        steward, principal = stack.token("impact-steward")
        stack.grant_sql(principal, "data_steward", chain.org)
        proposal = await post(stack, f"/terms/{term}/proposals", {**body, "logical_type": "string"})
        pages = await impact(stack, steward, proposal["proposal"]["id"])
        bound = [item for page in pages for item in page["bound"]]
        assert [item["contract_id"] for item in bound] == [seen]
        assert [c["column"] for c in bound[0]["columns"]] == ["orders_total", "orderQuantity"]
        assert {c["major"] for c in bound[0]["columns"]} == {1}
        assert all(page["new_matches"] == [] for page in pages)  # no name or synonym added
        assert hidden not in str(pages)
        # The Global admin sees the blocked Team's contract too.
        admin_pages = await impact(stack, stack.admin_token, proposal["proposal"]["id"])
        admin_bound = {item["contract_id"] for page in admin_pages for item in page["bound"]}
        assert admin_bound == {seen, hidden}


async def test_a_new_synonym_lists_new_matches_and_skips_bound_opted_out_and_reserved_columns(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        hidden_team = await stack.team_in_org(chain.org, "hidden")
        term, body = await approved_term(stack, chain.org, "Order Total")
        seen = await published(stack, chain.team, orders_yaml(term))
        await published(stack, hidden_team, orders_yaml(term))
        block(stack, hidden_team)
        steward, principal = stack.token("impact-synonym")
        stack.grant_sql(principal, "data_steward", chain.org)
        change = {**body, "synonyms": ["Order Quantity", "Status"]}
        proposal = await post(stack, f"/terms/{term}/proposals", change)
        pages = await impact(stack, steward, proposal["proposal"]["id"])
        matches = [item for page in pages for item in page["new_matches"]]
        assert [item["contract_id"] for item in matches] == [seen]
        assert matches[0]["columns"] == [
            {
                "pointer": "/schema/0/properties/1",
                "column": "order_quantity",
                "major": None,
                "key": "order quantity",
            }
        ]
        assert all(page["bound"] == [] for page in pages)  # a minor change binds nothing anew


async def test_hidden_unknown_and_decided_proposals_are_refused(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term, body = await approved_term(stack, chain.org, "Order Weight")
        proposal = await post(stack, f"/terms/{term}/proposals", {**body, "meaning": "Changed."})
        version = proposal["proposal"]["id"]
        reader, principal = stack.token("impact-reader")
        stack.grant_sql(principal, "team_reader", chain.team)
        hidden = await stack.client.get(
            f"{GLOSSARY}/proposals/{version}/impact", headers=bearer(reader)
        )
        unknown = await stack.client.get(
            f"{GLOSSARY}/proposals/{uuid.uuid4()}/impact", headers=bearer(reader)
        )
        assert hidden.status_code == unknown.status_code == 404
        assert hidden.json()["type"] == unknown.json()["type"]
        bad = await stack.client.get(
            f"{GLOSSARY}/proposals/{version}/impact",
            params={"cursor": "nope"},
            headers=bearer(stack.admin_token),
        )
        assert bad.status_code == 422
        await post(stack, f"/proposals/{version}/withdraw")
        decided = await stack.client.get(
            f"{GLOSSARY}/proposals/{version}/impact", headers=bearer(stack.admin_token)
        )
        assert decided.status_code == 409
        assert decided.json()["type"] == "urn:dc:problem:term-proposal-decided"


async def test_paging_visits_every_visible_candidate_once(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term, body = await approved_term(stack, chain.org, "Order Size")
        contracts = [await published(stack, chain.team, orders_yaml(term)) for _ in range(5)]
        plain = (
            "apiVersion: v3.2.0\nkind: DataContract\n"
            f'id: urn:dc:impact:{uuid.uuid4().hex}\nversion: "1.0.0"\nstatus: active\n'
            "name: Plain\nschema:\n  - name: plain\n    properties:\n"
            "      - name: notes\n        logicalType: string\n"
        ).encode()
        unaffected = await published(stack, chain.team, plain)
        proposal = await post(stack, f"/terms/{term}/proposals", {**body, "logical_type": "number"})
        engine = make_async_engine(stack.contracts_db_url)
        sessions = make_session_factory(engine)
        try:
            visited: list[uuid.UUID] = []
            listed: list[str] = []
            cursor: uuid.UUID | None = None
            while True:
                async with sessions() as session:
                    version = (
                        await session.execute(
                            select(GlossaryTermVersion).where(
                                GlossaryTermVersion.id == uuid.UUID(proposal["proposal"]["id"])
                            )
                        )
                    ).scalar_one()
                    found = (
                        await session.execute(
                            select(GlossaryTerm).where(GlossaryTerm.id == uuid.UUID(term))
                        )
                    ).scalar_one()
                    current = (
                        await session.execute(
                            select(GlossaryTermVersion).where(
                                GlossaryTermVersion.id == found.current_version_id
                            )
                        )
                    ).scalar_one()
                    page = await impact_page(
                        session, found, version, current, FolderScope(all=True), cursor, 2
                    )
                listed += [str(item.contract_id) for item in page.bound]
                if page.next_cursor is None:
                    break
                cursor = decode_cursor(page.next_cursor)
                visited.append(cursor)
            assert listed == sorted(contracts)
            assert len(listed) == len(set(listed))
            # The unbound contract is a candidate too: a page may end on it with no entry.
            assert len(visited) == len(set(visited)) == 2
            assert uuid.UUID(unaffected) not in {uuid.UUID(c) for c in listed}
            async with sessions() as session:
                empty = await impact_page(
                    session, found, version, current, FolderScope(all=False), None, 2
                )
            assert empty.bound == []
            assert empty.new_matches == []
            assert empty.next_cursor is None
        finally:
            await engine.dispose()
