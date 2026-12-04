"""Glossary updates for contract editors and their Home page (IMPC-04, D-R8, T-22-20).

Owners have no push channel: they pull. ``GET /api/v1/contracts/contracts/{contract_id}/glossary-
updates`` tells an editor or admin which terms bound by the contract's Latest version moved to a
newer major or were deprecated; ``GET /api/v1/contracts/glossary-updates`` lists such contracts in
the caller's ``contract:update`` folders, page by page, with no total. A Consumer is refused the
contract route (the platform's uniform 404) and gets an empty Home page; a contract outside the
scope never appears.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
GLOSSARY = "/api/v1/glossary"
CONTRACTS = "/api/v1/contracts"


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
        "meaning": "A business term used in the tests.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": str(me.json()["principal_id"])},
    }
    term = await post(stack, f"/folders/{folder}/terms", body)
    await post(stack, f"/proposals/{term['proposal']['id']}/approve")
    return str(term["id"]), body


async def breaking_change(stack: Any, term: str, body: dict[str, Any]) -> None:
    proposal = await post(stack, f"/terms/{term}/proposals", {**body, "logical_type": "integer"})
    await post(
        stack, f"/proposals/{proposal['proposal']['id']}/approve", {"change_type": "breaking"}
    )


def bound_yaml(*terms: str) -> bytes:
    lines = [
        "apiVersion: v3.2.0",
        "kind: DataContract",
        f"id: urn:dc:updates:{uuid.uuid4().hex}",
        'version: "1.0.0"',
        "status: active",
        "name: Orders",
        "schema:",
        "  - name: orders",
        "    properties:",
    ]
    for n, term in enumerate(terms):
        lines += [
            f"      - name: column_{n}",
            "        logicalType: string",
            "        authoritativeDefinitions:",
            "          - type: glossary",
            f"            url: https://dc.example/api/v1/glossary/terms/{term}/versions/1",
        ]
    return ("\n".join(lines) + "\n").encode()


async def published(stack: Any, folder: str, body: bytes) -> str:
    contract, draft, etag = await stack.create_contract(folder, body)
    answer = await stack.publish(contract, draft, etag)
    assert answer.status_code == 201, answer.text
    return str(contract)


async def home(stack: Any, token: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params = {"cursor": cursor} if cursor else {}
        answer = await stack.client.get(
            f"{CONTRACTS}/glossary-updates", params=params, headers=bearer(token)
        )
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert set(body) == {"items", "next_cursor"}, "no total or count"
        items += body["items"]
        cursor = body["next_cursor"]
        if cursor is None:
            return items


async def test_an_editor_sees_a_superseded_major_and_a_deprecated_term(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other = await stack.chain()
        moved, moved_body = await approved_term(stack, chain.org, "Order Total")
        retired, _ = await approved_term(stack, chain.org, "Order Note")
        steady, _ = await approved_term(stack, chain.org, "Order Day")
        contract = await published(stack, chain.team, bound_yaml(moved, retired, steady))
        untouched = await published(stack, chain.team, bound_yaml(steady))
        elsewhere_term, elsewhere_body = await approved_term(stack, other.org, "Order Total")
        elsewhere = await published(stack, other.team, bound_yaml(elsewhere_term))
        await breaking_change(stack, moved, moved_body)
        await breaking_change(stack, elsewhere_term, elsewhere_body)
        await post(stack, f"/terms/{retired}/deprecate")

        editor, principal = stack.token("updates-editor")
        stack.grant_sql(principal, "team_editor", chain.team)
        answer = await stack.client.get(
            f"{CONTRACTS}/contracts/{contract}/glossary-updates", headers=bearer(editor)
        )
        assert answer.status_code == 200, answer.text
        updates = {u["term_id"]: u for u in answer.json()["updates"]}
        assert updates == {
            moved: {
                "term_id": moved,
                "name": "Order Total",
                "pinned_major": 1,
                "current_major": 2,
                "state": "superseded",
            },
            retired: {
                "term_id": retired,
                "name": "Order Note",
                "pinned_major": 1,
                "current_major": 1,
                "state": "deprecated",
            },
        }
        calm = await stack.client.get(
            f"{CONTRACTS}/contracts/{untouched}/glossary-updates", headers=bearer(editor)
        )
        assert calm.status_code == 200
        assert calm.json()["updates"] == []

        listed = await home(stack, editor)
        assert [item["contract_id"] for item in listed] == [contract]
        assert {u["term_id"] for u in listed[0]["updates"]} == {moved, retired}
        assert listed[0]["semver"] == "1.0.0"
        assert elsewhere not in str(listed)
        admin_listed = {item["contract_id"] for item in await home(stack, stack.admin_token)}
        assert {contract, elsewhere} <= admin_listed
        assert untouched not in admin_listed


async def test_a_consumer_is_refused_the_contract_route_and_gets_an_empty_home(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        moved, body = await approved_term(stack, chain.org, "Order Total")
        contract = await published(stack, chain.team, bound_yaml(moved))
        await breaking_change(stack, moved, body)
        consumer, principal = stack.token("updates-consumer")
        stack.grant_sql(principal, "consumer", chain.team)
        refused = await stack.client.get(
            f"{CONTRACTS}/contracts/{contract}/glossary-updates", headers=bearer(consumer)
        )
        # The platform answers a refused folder permission with the uniform 404 (no oracle).
        assert refused.status_code == 404, refused.text
        assert await home(stack, consumer) == []
        stranger, _ = stack.token("updates-stranger")
        hidden = await stack.client.get(
            f"{CONTRACTS}/contracts/{contract}/glossary-updates", headers=bearer(stranger)
        )
        unknown = await stack.client.get(
            f"{CONTRACTS}/contracts/{uuid.uuid4()}/glossary-updates", headers=bearer(stranger)
        )
        assert hidden.status_code == unknown.status_code == 404
        assert await home(stack, stranger) == []
