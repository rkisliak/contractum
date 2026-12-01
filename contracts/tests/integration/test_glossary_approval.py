"""Who may decide a glossary proposal: the four-eyes and downgrade rules for every persona.

Only Data Stewards of the term's folder (or above) and the Global admin approve or reject. Nobody
decides their own proposal except the Global admin, whose approval is flagged. Only the Global
admin approves a proposal that lowers the classification, and that approval is flagged too; a
steward may still reject it. Editors and Organization admins read proposals but cannot decide
them (403), and a steward of a sibling Team does not see the proposal at all (the uniform 404). A
refused decision writes nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from itertools import count
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
PERSONAS = (
    "team_editor",
    "project_editor",
    "org_admin",
    "team_steward",
    "org_steward",
    "global_admin",
)
STEWARDS = ("team_steward", "org_steward")
NOT_DECIDERS = ("team_editor", "project_editor", "org_admin")
Outcome = tuple[int, str | None]
OK: Outcome = (200, None)
FORBIDDEN: Outcome = (403, "forbidden")


def expected(decision: str, kind: str, persona: str) -> Outcome:
    """The answer of the persona deciding a proposal of this kind."""
    if persona in NOT_DECIDERS:
        return FORBIDDEN
    if persona == "global_admin":
        return OK
    if kind == "own":
        return (403, "self-approval-refused")
    if kind == "downgrade" and decision == "approve":
        return (403, "classification-downgrade-refused")
    return OK


@dataclass
class Persona:
    token: str
    principal_id: str


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": "The identifier a customer is known by.",
        "logical_type": "string",
        "classification": "confidential",
        "pii": True,
        "owner": {"type": "user", "id": owner_id},
    }
    body.update(overrides)
    return body


def outbox_count(stack: Any, sql: Sql) -> int:
    return int(sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"])


def version_row(stack: Any, sql: Sql, version_id: str) -> dict[str, Any]:
    return sql(
        stack.contracts_db_url,
        "SELECT state, decided_by, self_approved, classification_lowered, decision_reason "
        "FROM glossary_term_version WHERE id = %s",
        version_id,
    )[0]


def last_event(stack: Any, sql: Sql) -> dict[str, Any]:
    return sql(
        stack.contracts_db_url, "SELECT action, before, after FROM outbox ORDER BY id DESC LIMIT 1"
    )[0]


def outcome_of(response: httpx.Response) -> Outcome:
    if response.status_code == 200:
        return OK
    assert response.headers["content-type"] == "application/problem+json", response.text
    return response.status_code, str(response.json()["type"]).removeprefix("urn:dc:problem:")


async def post(
    stack: Any, path: str, token: str, body: dict[str, Any] | None = None
) -> httpx.Response:
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(token), **({} if body is None else {"json": body})
    )
    return response


async def decide(stack: Any, decision: str, version_id: str, token: str) -> httpx.Response:
    body = {"reason": "Say what the term covers."} if decision == "reject" else None
    return await post(stack, f"/proposals/{version_id}/{decision}", token, body)


async def personas(stack: Any, chain: Any) -> dict[str, Persona]:
    grants = {
        "team_editor": ("team_editor", chain.team),
        "project_editor": ("project_editor", chain.project),
        "org_admin": ("org_admin", chain.org),
        "team_steward": ("data_steward", chain.team),
        "org_steward": ("data_steward", chain.org),
    }
    people: dict[str, Persona] = {}
    for name, (role, folder) in grants.items():
        token, principal_id = stack.token(name)
        stack.grant_sql(principal_id, role, folder)
        people[name] = Persona(token, principal_id)
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    people["global_admin"] = Persona(stack.admin_token, str(me.json()["principal_id"]))
    return people


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_only_stewards_and_the_global_admin_decide_with_four_eyes_and_the_downgrade_rule(
    make_stack: MakeStack, sql: Sql, decision: str
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        people = await personas(stack, chain)
        author_token, author_id = stack.token("author")
        stack.grant_sql(author_id, "team_editor", chain.team)
        numbers = count(1)

        async def proposal(kind: str, persona: str) -> str:
            """A fresh pending proposal of ``kind`` for ``persona`` to decide."""
            name = f"{decision} {kind} {next(numbers)}"
            if kind == "own":
                who = people[persona]
                made = await post(
                    stack,
                    f"/folders/{chain.team}/terms",
                    who.token,
                    term_body(name, who.principal_id),
                )
                assert made.status_code == 201, made.text
                return str(made.json()["proposal"]["id"])
            made = await post(
                stack, f"/folders/{chain.team}/terms", author_token, term_body(name, author_id)
            )
            assert made.status_code == 201, made.text
            if kind == "other":
                return str(made.json()["proposal"]["id"])
            # A downgrade: an approved term, then a change to a lower level and PII no.
            approved = await post(
                stack, f"/proposals/{made.json()['proposal']['id']}/approve", stack.admin_token
            )
            assert approved.status_code == 200, approved.text
            change = await post(
                stack,
                f"/terms/{made.json()['id']}/proposals",
                author_token,
                term_body(name, author_id, classification="internal", pii=False),
            )
            assert change.status_code == 201, change.text
            assert change.json()["proposal"]["classification_lowered"] is True
            return str(change.json()["proposal"]["id"])

        seen: dict[tuple[str, str], Outcome] = {}
        for kind in ("other", "own", "downgrade"):
            for persona in PERSONAS:
                version_id = await proposal(kind, persona)
                events_before = outbox_count(stack, sql)
                answer = await decide(stack, decision, version_id, people[persona].token)
                seen[(kind, persona)] = outcome_of(answer)
                row = version_row(stack, sql, version_id)
                if answer.status_code != 200:
                    # A refusal writes nothing.
                    assert row["state"] == "proposed", (kind, persona)
                    assert outbox_count(stack, sql) == events_before, (kind, persona)
                    continue
                event = last_event(stack, sql)
                assert outbox_count(stack, sql) == events_before + 1
                assert row["decided_by"] == people[persona].principal_id
                if decision == "approve":
                    assert row["state"] == "approved"
                    assert event["action"] == "glossary_term.version_approved"
                    # Every exception to the rules is flagged, on the row and in the event.
                    assert row["self_approved"] is (kind == "own"), (kind, persona)
                    assert event["after"]["version"]["self_approved"] is (kind == "own")
                    assert event["after"]["version"]["classification_lowered"] is (
                        kind == "downgrade"
                    )
                else:
                    assert row["state"] == "rejected"
                    assert row["self_approved"] is False
                    assert row["decision_reason"] == "Say what the term covers."
                    assert event["action"] == "glossary_term.version_rejected"
                    assert "Say what" not in str(event)

        want = {
            (kind, persona): expected(decision, kind, persona)
            for kind in ("other", "own", "downgrade")
            for persona in PERSONAS
        }
        assert seen == want


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_steward_of_a_sibling_team_or_an_outsider_does_not_see_the_proposal(
    make_stack: MakeStack, sql: Sql, decision: str
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.team_in_org(chain.org, "sibling")
        author_token, author_id = stack.token("author")
        sibling_steward, sibling_id = stack.token("sibling-steward")
        reader, reader_id = stack.token("reader")
        outsider, _ = stack.token("outsider")
        stack.grant_sql(author_id, "team_editor", chain.team)
        stack.grant_sql(sibling_id, "data_steward", sibling)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        made = await post(
            stack, f"/folders/{chain.team}/terms", author_token, term_body("Hidden", author_id)
        )
        assert made.status_code == 201, made.text
        version_id = str(made.json()["proposal"]["id"])
        events_before = outbox_count(stack, sql)
        for token in (sibling_steward, reader, outsider):
            answer = await decide(stack, decision, version_id, token)
            assert outcome_of(answer) == (404, "not-found"), answer.text
        unknown = await decide(stack, decision, "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa", outsider)
        assert outcome_of(unknown) == (404, "not-found")
        assert stable(unknown) == stable(await decide(stack, decision, version_id, outsider))
        anonymous = await stack.client.post(f"{GLOSSARY}/proposals/{version_id}/{decision}")
        assert anonymous.status_code == 401
        assert version_row(stack, sql, version_id)["state"] == "proposed"
        assert outbox_count(stack, sql) == events_before


def stable(response: httpx.Response) -> dict[str, Any]:
    body = dict(response.json())
    for volatile in ("request_id", "instance", "trace_id"):
        body.pop(volatile, None)
    return body
