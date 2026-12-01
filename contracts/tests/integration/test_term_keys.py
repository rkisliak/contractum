"""Matching keys of the mandatory-binding switch against the real database (MAND-01 to MAND-03).

``rebuild_term_keys`` stamps ``approved_since`` on the name and synonym keys of an approved head,
keeps it for a key an earlier approved version already had and leaves it null for a proposal head
and for abbreviation rows. ``resolve_term_keys`` answers only the document's own column keys that
equal a name or synonym key of an approved term in the chain: never an abbreviation spelling, a
proposed or deprecated term, or a term outside the chain.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any

import pytest
from dc_contracts.glossary.facts import chain_of, draft_term_resolver, resolve_term_keys
from dc_contracts.glossary.models import GlossaryTermKey
from sqlalchemy import select

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
GLOSSARY = "/api/v1/glossary"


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


async def post(stack: Any, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(stack.admin_token), json=body or {}
    )
    assert response.status_code in (200, 201), response.text
    answer: dict[str, Any] = response.json()
    return answer


async def admin_id(stack: Any) -> str:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    return str(me.json()["principal_id"])


async def approved(stack: Any, folder: str, body: dict[str, Any]) -> str:
    term = await post(stack, f"/folders/{folder}/terms", body)
    await post(stack, f"/proposals/{term['proposal']['id']}/approve")
    return str(term["id"])


async def key_rows(stack: Any, term_id: str) -> dict[str, tuple[str, datetime | None]]:
    async with stack.contracts_app.state.session_factory() as session:
        rows = (
            await session.execute(
                select(
                    GlossaryTermKey.key, GlossaryTermKey.kind, GlossaryTermKey.approved_since
                ).where(GlossaryTermKey.term_id == uuid.UUID(term_id))
            )
        ).all()
    return {row.key: (row.kind, row.approved_since) for row in rows}


def team_chain(stack: Any, chain: Any) -> tuple[uuid.UUID, ...]:
    return chain_of(
        (uuid.UUID(stack.root_id), uuid.UUID(chain.org), uuid.UUID(chain.project)),
        uuid.UUID(chain.team),
    )


def columns(*names: str, owner: str = "order") -> dict[str, Any]:
    return {
        "apiVersion": "v3.2.0",
        "schema": [{"name": owner, "properties": [{"name": name} for name in names]}],
    }


async def test_approval_dates_are_stamped_kept_and_left_null(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        owner = await admin_id(stack)
        base = term_body("Customer Code", owner, synonyms=["Client Code"])
        term_id = await approved(stack, chain.org, base)
        first = await key_rows(stack, term_id)
        assert first["customer code"][0] == "name"
        assert first["client code"][0] == "synonym"
        assert first["customer code"][1] is not None
        assert first["client code"][1] is not None
        abbreviations = [since for kind, since in first.values() if kind == "abbreviation"]
        assert abbreviations, "the built-in list gives 'cust code'"
        assert all(since is None for since in abbreviations)

        change = await post(
            stack,
            f"/terms/{term_id}/proposals",
            {**base, "synonyms": ["Client Code", "Buyer Code"]},
        )
        # a pending change proposal leaves the approved head's keys as they were
        assert await key_rows(stack, term_id) == first
        await post(stack, f"/proposals/{change['proposal']['id']}/approve")
        second = await key_rows(stack, term_id)
        assert second["customer code"][1] == first["customer code"][1]
        assert second["client code"][1] == first["client code"][1]
        new_since = second["buyer code"][1]
        assert new_since is not None
        old_since = first["customer code"][1]
        assert old_since is not None
        assert new_since > old_since

        pending = await post(stack, f"/folders/{chain.org}/terms", term_body("Pending Code", owner))
        rows = await key_rows(stack, str(pending["id"]))
        assert rows["pending code"][1] is None


async def test_only_approved_name_and_synonym_keys_in_the_chain_match(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.folder(chain.project, "sibling")
        owner = await admin_id(stack)
        await approved(
            stack, chain.org, term_body("Customer Code", owner, synonyms=["Client Code"])
        )
        await approved(stack, chain.org, term_body("Order ID", owner))
        deprecated = await approved(stack, chain.org, term_body("Legacy Flag", owner))
        await post(stack, f"/terms/{deprecated}/deprecate")
        await post(stack, f"/folders/{chain.org}/terms", term_body("Pending Name", owner))
        await approved(stack, sibling, term_body("Sibling Code", owner))
        document = columns(
            "customer_code",
            "ClientCode",
            "cust_code",  # an abbreviation spelling: never a match
            "id",  # reserved: matches only as "order id" (object "order")
            "legacy_flag",
            "pending_name",
            "sibling_code",
            "unrelated",
        )
        async with stack.contracts_app.state.session_factory() as session:
            keys = await resolve_term_keys(session, document, team_chain(stack, chain))
        assert sorted(keys) == ["client code", "customer code", "order id"]
        for value in keys.values():
            assert datetime.fromisoformat(value["since"]).tzinfo is not None

        # the sibling folder's chain sees the Organization's terms and its own, ROOT none of them
        async with stack.contracts_app.state.session_factory() as session:
            sibling_keys = await resolve_term_keys(
                session,
                document,
                chain_of(
                    (uuid.UUID(stack.root_id), uuid.UUID(chain.org), uuid.UUID(chain.project)),
                    uuid.UUID(sibling),
                ),
            )
        assert sorted(sibling_keys) == ["client code", "customer code", "order id", "sibling code"]
        async with stack.contracts_app.state.session_factory() as session:
            assert await resolve_term_keys(session, document, (uuid.UUID(stack.root_id),)) == {}


async def test_the_draft_resolver_sends_facts_and_keys_together(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        owner = await admin_id(stack)
        await approved(stack, chain.org, term_body("Customer Code", owner))
        document = {
            "apiVersion": "v3.1.0",
            "kind": "DataContract",
            "id": "urn:datacontract:test:keys",
            "version": "1.0.0",
            "status": "active",
            "schema": [
                {"name": "orders", "properties": [{"name": "customer_code"}, {"name": "x"}]}
            ],
        }
        contract_id, draft_id, _etag = await stack.create_contract(
            chain.team, json.dumps(document).encode(), "application/json"
        )
        resolver = draft_term_resolver(
            uuid.UUID(contract_id), uuid.UUID(draft_id), team_chain(stack, chain)
        )
        async with stack.contracts_app.state.session_factory() as session:
            facts = await resolver(session)
        assert facts.facts == {}
        assert list(facts.keys) == ["customer code"]
