"""Term facts against the real database (BIND-02, BIND-07, D-R1).

``resolve_term_facts`` answers every distinct ``(term, major)`` of a document from the contract
folder's own chain with one statement: approved, superseded, deprecated, proposed or not_found.
A term in a sibling folder answers exactly like an unknown id, and the answer takes no caller, so
two publishers with different grants get the same facts for the same document.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from typing import Any

import pytest
from dc_contracts.glossary.facts import chain_of, resolve_term_facts
from dc_odcs import term_fact_key
from sqlalchemy import event

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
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


async def propose(stack: Any, folder: str, body: dict[str, Any]) -> dict[str, Any]:
    return await post(stack, f"/folders/{folder}/terms", body)


async def approved(stack: Any, folder: str, body: dict[str, Any]) -> str:
    term = await propose(stack, folder, body)
    await post(stack, f"/proposals/{term['proposal']['id']}/approve")
    return str(term["id"])


async def seed_terms(stack: Any, folder: str, sibling: str) -> dict[str, str]:
    owner = await admin_id(stack)
    ids: dict[str, str] = {}
    ids["approved"] = await approved(
        stack, folder, term_body("Order Total", owner, unit="EUR", allowed_values=["A", "B"])
    )
    base = term_body("Customer Code", owner)
    ids["moved"] = await approved(stack, folder, base)
    change = await post(
        stack, f"/terms/{ids['moved']}/proposals", {**base, "logical_type": "integer"}
    )
    await post(stack, f"/proposals/{change['proposal']['id']}/approve")
    ids["deprecated"] = await approved(stack, folder, term_body("Legacy Flag", owner))
    await post(stack, f"/terms/{ids['deprecated']}/deprecate")
    ids["proposed"] = str((await propose(stack, folder, term_body("Pending Name", owner)))["id"])
    rejected = await propose(stack, folder, term_body("Rejected Name", owner))
    await post(stack, f"/proposals/{rejected['proposal']['id']}/reject", {"reason": "no"})
    ids["rejected"] = str(rejected["id"])
    ids["sibling"] = await approved(stack, sibling, term_body("Sibling Code", owner))
    return ids


def document(pairs: list[tuple[str, int]]) -> dict[str, Any]:
    properties = [
        {
            "name": f"c{index}",
            "authoritativeDefinitions": [
                {
                    "type": "glossary",
                    "url": f"https://dc.example/api/v1/glossary/terms/{term}/versions/{major}",
                }
            ],
        }
        for index, (term, major) in enumerate(pairs)
    ]
    return {"apiVersion": "v3.2.0", "schema": [{"name": "t", "properties": properties}]}


@contextmanager
def counting(engine: Any) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


async def test_every_state_resolves_in_one_statement(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.folder(chain.project, "sibling")
        ids = await seed_terms(stack, chain.org, sibling)
        team_chain = chain_of(
            (uuid.UUID(stack.root_id), uuid.UUID(chain.org), uuid.UUID(chain.project)),
            uuid.UUID(chain.team),
        )
        pairs = [
            (ids["approved"], 1),
            (ids["approved"], 5),
            (ids["moved"], 1),
            (ids["moved"], 2),
            (ids["deprecated"], 1),
            (ids["proposed"], 1),
            (ids["proposed"], 2),
            (ids["rejected"], 1),
            (ids["sibling"], 1),
            (UNKNOWN, 1),
        ]
        factory = stack.contracts_app.state.session_factory
        async with factory() as session:
            with counting(session.bind) as statements:
                facts = await resolve_term_facts(session, document(pairs), team_chain)
        assert len(statements) == 1

        def fact(term: str, major: int) -> dict[str, Any]:
            found: dict[str, Any] = facts.facts[term_fact_key(term, major)]
            return found

        top = fact(ids["approved"], 1)
        assert top == {
            "state": "approved",
            "term_id": ids["approved"],
            "major": 1,
            "version": "1.0",
            "logical_type": "string",
            "format": None,
            "unit": "EUR",
            "classification": "internal",
            "pii": False,
            "allowed_values": ["A", "B"],
        }
        assert "meaning" not in top
        assert fact(ids["moved"], 1)["state"] == "superseded"
        assert fact(ids["moved"], 1)["version"] == "1.0"
        assert fact(ids["moved"], 1)["logical_type"] == "string"
        assert fact(ids["moved"], 2)["state"] == "approved"
        assert fact(ids["moved"], 2)["version"] == "2.0"
        assert fact(ids["moved"], 2)["logical_type"] == "integer"
        assert fact(ids["deprecated"], 1)["state"] == "deprecated"
        assert fact(ids["deprecated"], 1)["version"] == "1.0"
        assert fact(ids["proposed"], 1) == {
            "state": "proposed",
            "term_id": ids["proposed"],
            "major": 1,
        }
        for term, major in [
            (ids["approved"], 5),
            (ids["proposed"], 2),
            (ids["rejected"], 1),
            (ids["sibling"], 1),
            (UNKNOWN, 1),
        ]:
            assert fact(term, major) == {"state": "not_found", "term_id": term, "major": major}
        assert facts.term_ids == tuple(sorted({uuid.UUID(t) for t, _ in pairs}))
        assert len(facts.bindings) == len(pairs)


async def test_a_sibling_folder_chain_sees_its_own_term_only(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.folder(chain.project, "sibling")
        owner = await admin_id(stack)
        team_term = await approved(stack, chain.team, term_body("Team Code", owner))
        sibling_chain = chain_of(
            (uuid.UUID(stack.root_id), uuid.UUID(chain.org), uuid.UUID(chain.project)),
            uuid.UUID(sibling),
        )
        team_chain = chain_of(sibling_chain[:-1], uuid.UUID(chain.team))
        doc = document([(team_term, 1)])
        factory = stack.contracts_app.state.session_factory
        async with factory() as session:
            seen = await resolve_term_facts(session, doc, team_chain)
            unseen = await resolve_term_facts(session, doc, sibling_chain)
        assert seen.facts[term_fact_key(team_term, 1)]["state"] == "approved"
        assert unseen.facts[term_fact_key(team_term, 1)] == {
            "state": "not_found",
            "term_id": team_term,
            "major": 1,
        }


def bound_yaml(odcs_id: str, approved_term: str, proposed_term: str) -> bytes:
    base = "https://anything.example/api/v1/glossary/terms"
    return (
        f'apiVersion: v3.2.0\nkind: DataContract\nid: {odcs_id}\nversion: "1.0.0"\n'
        "status: draft\nname: Orders\nschema:\n  - name: orders\n    properties:\n"
        "      - name: total\n        logicalType: string\n"
        "        authoritativeDefinitions:\n"
        f"          - type: glossary\n            url: {base}/{approved_term}/versions/1\n"
        "      - name: pending\n        logicalType: string\n"
        "        authoritativeDefinitions:\n"
        f"          - type: glossary\n            url: {base}/{proposed_term}/versions/1\n"
    ).encode()


async def test_two_publishers_with_different_grants_get_the_same_report(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        owner = await admin_id(stack)
        total = await approved(stack, chain.org, term_body("Order Total", owner))
        pending = str((await propose(stack, chain.org, term_body("Pending Code", owner)))["id"])
        contract, draft, _etag = await stack.create_contract(
            chain.team, bound_yaml(f"urn:dc:terms:{uuid.uuid4().hex}", total, pending)
        )
        reader, reader_id = stack.token("team-reader")
        stack.grant_sql(reader_id, "team_reader", chain.team)
        org_admin, org_admin_id = stack.token("org-admin")
        stack.grant_sql(org_admin_id, "org_admin", chain.org)

        reports = []
        for token in (reader, org_admin):
            response = await stack.client.post(
                f"/api/v1/contracts/contracts/{contract}/drafts/{draft}/validate",
                headers=bearer(token),
            )
            assert response.status_code == 200, response.text
            reports.append(response.json()["report"])

        assert reports[0]["glossary"] == reports[1]["glossary"]
        assert reports[0]["ref_facts"]["terms"] == reports[1]["ref_facts"]["terms"]
        pointer = "/schema/0/properties/{}/authoritativeDefinitions/0/url"
        assert reports[0]["glossary"]["bindings"] == [
            {
                "pointer": pointer.format(0),
                "term_id": total,
                "major": 1,
                "version": "1.0",
                "state": "approved",
            },
            {
                "pointer": pointer.format(1),
                "term_id": pending,
                "major": 1,
                "version": None,
                "state": "proposed",
            },
        ]
        assert reports[0]["ref_facts"]["terms"]["approved"] == 1
        assert reports[0]["ref_facts"]["terms"]["proposed"] == 1
