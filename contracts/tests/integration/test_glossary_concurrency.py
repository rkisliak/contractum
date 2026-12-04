"""Decision races on one glossary proposal: exactly one decision wins.

Every decision locks the term row first and reads the proposal again under the lock, so two
simultaneous decisions take turns: the first applies, the second sees a decided proposal and
answers 409 ``term-proposal-decided``. Requests run in parallel (``asyncio.gather`` through
``httpx.ASGITransport``) into one contracts app on real PostgreSQL, each on its own pooled
connection. Each scenario ends with the state and the outbox agreeing on the one winner.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
ROUNDS = 4
DECISION_ACTIONS = (
    "glossary_term.version_approved",
    "glossary_term.version_rejected",
    "glossary_term.proposal_withdrawn",
)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": "The identifier an order is known by.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }
    body.update(overrides)
    return body


def assert_decided(response: httpx.Response) -> None:
    assert response.status_code == 409, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"] == "urn:dc:problem:term-proposal-decided"


def versions(stack: Any, sql: Sql, term_id: str) -> list[dict[str, Any]]:
    return sql(
        stack.contracts_db_url,
        "SELECT id, state, major, minor FROM glossary_term_version WHERE term_id = %s ORDER BY id",
        term_id,
    )


def decisions(stack: Any, sql: Sql, term_id: str) -> list[str]:
    rows = sql(
        stack.contracts_db_url,
        "SELECT action FROM outbox WHERE aggregate_id = %s ORDER BY id",
        term_id,
    )
    return [row["action"] for row in rows if row["action"] in DECISION_ACTIONS]


async def post(
    stack: Any, path: str, token: str, body: dict[str, Any] | None = None
) -> httpx.Response:
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(token), **({} if body is None else {"json": body})
    )
    return response


async def propose(stack: Any, folder: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
    made = await post(stack, f"/folders/{folder}/terms", token, body)
    assert made.status_code == 201, made.text
    term: dict[str, Any] = made.json()
    return term


async def test_two_simultaneous_approvals_produce_exactly_one(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        author, author_id = stack.token("author")
        first, first_id = stack.token("steward-a")
        second, second_id = stack.token("steward-b")
        stack.grant_sql(author_id, "team_editor", chain.team)
        stack.grant_sql(first_id, "data_steward", chain.org)
        stack.grant_sql(second_id, "data_steward", chain.team)
        for round_no in range(ROUNDS):
            # A new term: one approval makes it 1.0.
            term = await propose(
                stack, chain.team, author, term_body(f"Order {round_no}", author_id)
            )
            version_id = term["proposal"]["id"]
            answers = await asyncio.gather(
                post(stack, f"/proposals/{version_id}/approve", first),
                post(stack, f"/proposals/{version_id}/approve", second),
            )
            statuses = sorted(answer.status_code for answer in answers)
            assert statuses == [200, 409], [answer.text for answer in answers]
            assert_decided(next(a for a in answers if a.status_code == 409))
            rows = versions(stack, sql, term["id"])
            assert [(r["state"], r["major"], r["minor"]) for r in rows] == [("approved", 1, 0)]
            assert decisions(stack, sql, term["id"]) == ["glossary_term.version_approved"]

            # A change: one approval numbers it 1.1, never 1.1 and 1.2.
            change = await post(
                stack,
                f"/terms/{term['id']}/proposals",
                author,
                term_body(f"Order {round_no}", author_id, meaning="The order's own number."),
            )
            assert change.status_code == 201, change.text
            change_id = change.json()["proposal"]["id"]
            answers = await asyncio.gather(
                post(stack, f"/proposals/{change_id}/approve", first),
                post(stack, f"/proposals/{change_id}/approve", second),
            )
            assert sorted(a.status_code for a in answers) == [200, 409], [a.text for a in answers]
            assert_decided(next(a for a in answers if a.status_code == 409))
            rows = versions(stack, sql, term["id"])
            assert [(r["state"], r["major"], r["minor"]) for r in rows] == [
                ("superseded", 1, 0),
                ("approved", 1, 1),
            ]
            assert decisions(stack, sql, term["id"]) == ["glossary_term.version_approved"] * 2


async def test_an_approval_racing_a_withdrawal_or_a_rejection_never_applies_both(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        other, other_id = stack.token("other-steward")
        stack.grant_sql(author_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(other_id, "data_steward", chain.org)
        rivals = {
            "withdraw": (author, None, "withdrawn", "glossary_term.proposal_withdrawn"),
            "reject": (
                other,
                {"reason": "Too broad."},
                "rejected",
                "glossary_term.version_rejected",
            ),
        }
        for rival, (token, body, rival_state, rival_action) in rivals.items():
            for round_no in range(ROUNDS):
                term = await propose(
                    stack, chain.team, author, term_body(f"{rival} {round_no}", author_id)
                )
                version_id = term["proposal"]["id"]
                approve, other_answer = await asyncio.gather(
                    post(stack, f"/proposals/{version_id}/approve", steward),
                    post(stack, f"/proposals/{version_id}/{rival}", token, body),
                )
                assert sorted([approve.status_code, other_answer.status_code]) == [200, 409], (
                    approve.text,
                    other_answer.text,
                )
                loser = approve if approve.status_code == 409 else other_answer
                assert_decided(loser)
                [row] = versions(stack, sql, term["id"])
                term_state = sql(
                    stack.contracts_db_url,
                    "SELECT state FROM glossary_term WHERE id = %s",
                    term["id"],
                )[0]["state"]
                if approve.status_code == 200:
                    assert (row["state"], term_state) == ("approved", "approved")
                    assert decisions(stack, sql, term["id"]) == ["glossary_term.version_approved"]
                else:
                    assert (row["state"], term_state) == (rival_state, rival_state)
                    assert decisions(stack, sql, term["id"]) == [rival_action]
