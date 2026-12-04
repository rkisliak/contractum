"""The glossary tracer: propose, approve and fetch a term version at its stable address.

One term travels through every layer: an editor proposes it in a Team, a Data Steward approves it
(the first approved version is 1.0 with a review-by date 12 months later), and
``/api/v1/glossary/terms/<id>/versions/1`` answers for every caller who may read it, while a user
of a sibling folder gets the uniform 404, recorded by identity as a refusal. A steward cannot
approve their own proposal; a Global admin can, and that approval is flagged. Each write leaves
exactly one outbox event, and no event carries the meaning, examples, synonyms or allowed values.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from dc_contracts.glossary.service import add_months

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
# Distinct markers: if any of them reaches an outbox row, content leaked into an event.
MEANING = "A meaning-marker-7f3a: the identifier a customer is known by."
EXAMPLE = "example-marker-91c2"
SYNONYM = "Client Key"
ALLOWED = "allowed-marker-55d0"
CONTENT_MARKERS = ("meaning-marker-7f3a", EXAMPLE, SYNONYM, ALLOWED)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": MEANING,
        "synonyms": [SYNONYM],
        "examples": [EXAMPLE],
        "logical_type": "string",
        "format": "uuid",
        "allowed_values": [ALLOWED],
        "unit": "id",
        "classification": "internal",
        "pii": True,
        "owner": {"type": "user", "id": owner_id},
    }
    body.update(overrides)
    return body


def outbox(stack: Any, sql: Sql) -> list[dict[str, Any]]:
    return sql(
        stack.contracts_db_url,
        "SELECT action, aggregate_type, aggregate_id, scope_path, before, after "
        "FROM outbox ORDER BY id",
    )


def denials(stack: Any, sql: Sql, principal_id: str) -> list[dict[str, Any]]:
    return sql(
        stack.identity_db_url,
        "SELECT aggregate_id, detail FROM outbox WHERE aggregate_type = 'authz' "
        "AND action = 'check.denied' AND actor->>'id' = %s ORDER BY id",
        principal_id,
    )


def assert_problem(response: httpx.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"urn:dc:problem:{slug}"
    return body


def stable(response: httpx.Response) -> dict[str, Any]:
    body = dict(response.json())
    for volatile in ("request_id", "instance", "trace_id"):
        body.pop(volatile, None)
    return body


def assert_no_content(row: dict[str, Any]) -> None:
    text = json.dumps([row["before"], row["after"]])
    for marker in CONTENT_MARKERS:
        assert marker not in text, (marker, row["action"])
    for key in ("meaning", "examples", "synonyms", "allowed_values", "decision_reason"):
        assert f'"{key}"' not in text, (key, row["action"])


async def propose(stack: Any, folder: str, token: str, body: dict[str, Any]) -> httpx.Response:
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}/folders/{folder}/terms", json=body, headers=bearer(token)
    )
    return response


async def approve(
    stack: Any, version_id: str, token: str, body: dict[str, Any] | None = None
) -> httpx.Response:
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}/proposals/{version_id}/approve",
        headers=bearer(token),
        **({} if body is None else {"json": body}),
    )
    return response


async def get(stack: Any, path: str, token: str) -> httpx.Response:
    response: httpx.Response = await stack.client.get(f"{GLOSSARY}{path}", headers=bearer(token))
    return response


async def admin_id(stack: Any) -> str:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    return str(me.json()["principal_id"])


async def test_a_term_is_proposed_approved_and_answers_at_its_stable_address(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        events_before = len(outbox(stack, sql))

        proposed = await propose(stack, chain.team, editor, term_body("Customer ID", editor_id))
        assert proposed.status_code == 201, proposed.text
        term = proposed.json()
        term_id, proposal = term["id"], term["proposal"]
        assert proposed.headers["Location"] == f"{GLOSSARY}/terms/{term_id}"
        assert term["state"] == "proposed"
        assert term["folder_id"] == chain.team
        assert term["current_version"] is None
        assert term["stable_url"] is None
        assert term["review_by"] is None
        assert proposal["state"] == "proposed"
        assert proposal["version"] == "1.0"
        assert proposal["change_type"] == "new"
        assert proposal["stable_url"] is None
        assert proposal["meaning"] == MEANING
        assert proposal["synonyms"] == [SYNONYM]
        assert proposal["owner"] == {"type": "user", "id": editor_id}
        assert proposal["proposed_by"] == editor_id
        events = outbox(stack, sql)
        assert len(events) == events_before + 1  # exactly one event per write
        assert events[-1]["action"] == "glossary_term.proposed"
        assert events[-1]["aggregate_type"] == "glossary_term"
        assert str(events[-1]["aggregate_id"]) == term_id
        assert events[-1]["after"]["version"]["content_sha256"] == proposal["content_sha256"]
        assert_no_content(events[-1])

        # The stable address resolves only released versions: nothing yet.
        assert_problem(await get(stack, f"/terms/{term_id}/versions/1", steward), 404, "not-found")

        approved = await approve(stack, proposal["id"], steward)
        assert approved.status_code == 200, approved.text
        head = approved.json()
        today = datetime.now(UTC).date()
        assert head["state"] == "approved"
        assert head["proposal"] is None
        assert head["review_by"] == add_months(today, 12).isoformat()
        assert head["stable_url"] == f"{GLOSSARY}/terms/{term_id}/versions/1"
        current = head["current_version"]
        assert current["id"] == proposal["id"]
        assert current["version"] == "1.0"
        assert current["state"] == "approved"
        assert current["decided_by"] == steward_id
        assert current["self_approved"] is False
        events = outbox(stack, sql)
        assert len(events) == events_before + 2
        approved_event = events[-1]
        assert approved_event["action"] == "glossary_term.version_approved"
        assert approved_event["before"]["state"] == "proposed"
        assert approved_event["after"]["state"] == "approved"
        assert approved_event["after"]["version"]["self_approved"] is False
        assert approved_event["after"]["version"]["classification_lowered"] is False
        assert [str(i) for i in approved_event["scope_path"]][-1] == chain.team
        assert_no_content(approved_event)

        for token in (editor, steward):
            by_major = await get(stack, f"/terms/{term_id}/versions/1", token)
            exact = await get(stack, f"/terms/{term_id}/versions/1.0", token)
            assert by_major.status_code == 200, by_major.text
            assert by_major.json() == exact.json()
            assert by_major.json()["major"] == 1
            assert by_major.json()["term_state"] == "approved"
            assert by_major.json()["stable_url"] == f"{GLOSSARY}/terms/{term_id}/versions/1"
        for ref in ("2", "1.1", "x", "01", "1.0.0", "0", "-1", "1.", "9999999999"):
            assert_problem(
                await get(stack, f"/terms/{term_id}/versions/{ref}", steward), 404, "not-found"
            )

        # A decided proposal stays decided: the second approval is a 409 and writes nothing.
        again = await approve(stack, proposal["id"], steward)
        assert_problem(again, 409, "term-proposal-decided")
        assert len(outbox(stack, sql)) == events_before + 2


async def test_lower_folders_read_ancestor_terms_and_siblings_get_the_recorded_404(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.folder(chain.project, "sibling")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        neighbour, neighbour_id = stack.token("neighbour")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        stack.grant_sql(neighbour_id, "team_reader", sibling)
        owner = await admin_id(stack)

        org_term = await propose(stack, chain.org, stack.admin_token, term_body("Order", owner))
        team_term = await propose(
            stack,
            chain.team,
            stack.admin_token,
            term_body("Basket", owner, synonyms=["Basket Key"]),
        )
        pending = await propose(
            stack, chain.team, stack.admin_token, term_body("Cart", owner, synonyms=["Cart Key"])
        )
        for created in (org_term, team_term, pending):
            assert created.status_code == 201, created.text
        for created in (org_term, team_term):
            decided = await approve(stack, created.json()["proposal"]["id"], steward)
            assert decided.status_code == 200, decided.text
        org_id, team_id = org_term.json()["id"], team_term.json()["id"]
        pending_id = pending.json()["id"]

        # The Team reader reads the term of its Organization (an ancestor) and of its own Team.
        for term_id in (org_id, team_id):
            read = await get(stack, f"/terms/{term_id}", reader)
            assert read.status_code == 200, read.text
            assert read.json()["current_version"]["version"] == "1.0"
            assert read.json()["proposal"] is None  # a reader never sees proposals
            assert (await get(stack, f"/terms/{term_id}/versions/1", reader)).status_code == 200
        # The sibling Team's reader reads the Organization term but never the other Team's term.
        assert (await get(stack, f"/terms/{org_id}", neighbour)).status_code == 200
        unknown = await get(stack, f"/terms/{UNKNOWN}", neighbour)
        assert_problem(unknown, 404, "not-found")
        before = len(denials(stack, sql, neighbour_id))
        hidden = await get(stack, f"/terms/{team_id}", neighbour)
        hidden_version = await get(stack, f"/terms/{team_id}/versions/1", neighbour)
        assert stable(hidden) == stable(unknown)
        assert_problem(hidden_version, 404, "not-found")
        rows = denials(stack, sql, neighbour_id)[before:]
        assert [str(r["aggregate_id"]) for r in rows] == [chain.team, chain.team]
        assert [r["detail"]["permission"] for r in rows] == ["glossary:read-approved"] * 2
        assert [r["detail"]["route"] for r in rows] == [
            "/api/v1/glossary/terms/{term_id}",
            "/api/v1/glossary/terms/{term_id}/versions/{ref}",
        ]

        # A proposal is never visible to a reader, even in its own Team; it is recorded under
        # glossary:read, the permission proposals need.
        before = len(denials(stack, sql, reader_id))
        assert stable(await get(stack, f"/terms/{pending_id}", reader)) == stable(unknown)
        rows = denials(stack, sql, reader_id)[before:]
        assert [r["detail"]["permission"] for r in rows] == ["glossary:read"]
        # The steward of the Organization sees the pending proposal of the Team term.
        seen = await get(stack, f"/terms/{pending_id}", steward)
        assert seen.status_code == 200, seen.text
        assert seen.json()["proposal"]["name"] == "Cart"
        assert seen.json()["current_version"] is None

        # An identity outage is 503, never an unfiltered answer.
        stack.identity_link.down = True
        try:
            assert_problem(await get(stack, f"/terms/{org_id}", reader), 503, "service-unavailable")
        finally:
            stack.identity_link.down = False


async def test_four_eyes_a_steward_never_approves_their_own_proposal_a_global_admin_is_flagged(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        steward, steward_id = stack.token("steward")
        editor, editor_id = stack.token("editor")
        reader, reader_id = stack.token("reader")
        stack.grant_sql(steward_id, "data_steward", chain.team)
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(reader_id, "team_reader", chain.team)

        own = await propose(stack, chain.team, steward, term_body("Invoice", steward_id))
        assert own.status_code == 201, own.text
        own_version = own.json()["proposal"]["id"]
        events_before = len(outbox(stack, sql))
        refused = await approve(stack, own_version, steward)
        assert_problem(refused, 403, "self-approval-refused")
        assert len(outbox(stack, sql)) == events_before  # nothing written
        state = await get(stack, f"/terms/{own.json()['id']}", steward)
        assert state.json()["state"] == "proposed"

        # An editor may read the folder but not approve (403); a reader holds no glossary:read
        # there, so the proposal does not exist for it (404).
        assert_problem(await approve(stack, own_version, editor), 403, "forbidden")
        assert_problem(await approve(stack, own_version, reader), 404, "not-found")
        assert_problem(await approve(stack, UNKNOWN, steward), 404, "not-found")

        # A past review date is a field error; a chosen future date is kept.
        past = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
        bad_date = assert_problem(
            await approve(stack, own_version, stack.admin_token, {"review_by": past}),
            422,
            "validation-error",
        )
        assert bad_date["errors"][0]["pointer"] == "/body/review_by"
        for extra in ({"review_by": "2030-02-30"}, {"reason": "x"}, {"review_by": 20300101}):
            assert_problem(
                await approve(stack, own_version, stack.admin_token, extra),
                422,
                "validation-error",
            )
        chosen = date(datetime.now(UTC).year + 2, 6, 30).isoformat()
        by_admin = await approve(stack, own_version, stack.admin_token, {"review_by": chosen})
        assert by_admin.status_code == 200, by_admin.text
        assert by_admin.json()["review_by"] == chosen
        assert by_admin.json()["current_version"]["self_approved"] is False

        # The Global admin may approve its own proposal; the row and the event carry the flag.
        admin = await admin_id(stack)
        mine = await propose(
            stack,
            chain.team,
            stack.admin_token,
            term_body("Ledger", admin, synonyms=["Ledger Key"]),
        )
        assert mine.status_code == 201, mine.text
        flagged = await approve(stack, mine.json()["proposal"]["id"], stack.admin_token)
        assert flagged.status_code == 200, flagged.text
        assert flagged.json()["current_version"]["self_approved"] is True
        row = sql(
            stack.contracts_db_url,
            "SELECT self_approved, decided_by FROM glossary_term_version WHERE id = %s",
            mine.json()["proposal"]["id"],
        )[0]
        assert row == {"self_approved": True, "decided_by": admin}
        event = outbox(stack, sql)[-1]
        assert event["action"] == "glossary_term.version_approved"
        assert event["after"]["version"]["self_approved"] is True
        assert_no_content(event)


async def test_proposals_are_validated_strictly_and_the_owner_must_exist(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        reader, reader_id = stack.token("reader")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        events_before = len(outbox(stack, sql))

        def body(**overrides: Any) -> dict[str, Any]:
            return {**term_body(f"Term {uuid.uuid4().hex[:6]}", editor_id), **overrides}

        missing = body()
        del missing["classification"]
        invalid = [
            missing,
            body(extra="x"),
            body(name=""),
            body(name="x" * 121),
            body(name="Bad\tname"),
            body(meaning=" "),
            body(meaning="m" * 2001),
            body(synonyms=[f"s{i}" for i in range(21)]),
            body(synonyms=["Same", "Same"]),
            body(examples=["e" * 201]),
            body(allowed_values=["a", "a"]),
            body(allowed_values=[f"v{i}" for i in range(101)]),
            body(format="f" * 65),
            body(unit="u" * 33),
            body(logical_type="text"),
            body(classification="secret"),
            body(pii="yes"),
            body(owner={"type": "service_account", "id": "sa:x"}),
            body(owner={"type": "user", "id": ""}),
            body(meaning="nul \u0000 inside"),
        ]
        for payload in invalid:
            assert_problem(
                await propose(stack, chain.team, editor, payload), 422, "validation-error"
            )

        # A name without a letter or a number has no key.
        no_key = assert_problem(
            await propose(stack, chain.team, editor, body(name="--")), 422, "validation-error"
        )
        assert no_key["errors"][0]["pointer"] == "/body/name"

        # An owner that names nobody is a field error that never echoes the id.
        ghost = f"local:{uuid.uuid4()}"
        refused = assert_problem(
            await propose(stack, chain.team, editor, body(owner={"type": "user", "id": ghost})),
            422,
            "validation-error",
        )
        assert refused["errors"][0]["pointer"] == "/body/owner"
        assert ghost not in json.dumps(refused)
        assert len(outbox(stack, sql)) == events_before  # nothing was written

        # A local group is a valid owner; optional fields may be left out.
        group = await stack.local_group(chain.org, "data-owners")
        minimal = {
            "name": "Group Owned",
            "meaning": "Owned by a group.",
            "logical_type": "integer",
            "classification": "public",
            "pii": False,
            "owner": {"type": "local_group", "id": group},
        }
        created = await propose(stack, chain.team, editor, minimal)
        assert created.status_code == 201, created.text
        assert created.json()["proposal"]["owner"] == {"type": "local_group", "id": group}
        assert created.json()["proposal"]["synonyms"] == []

        # A reader sees the folder but may not propose (403); an outsider gets the uniform 404.
        outsider, _ = stack.token("outsider")
        assert_problem(await propose(stack, chain.team, reader, body()), 403, "forbidden")
        assert_problem(await propose(stack, chain.team, outsider, body()), 404, "not-found")
        assert_problem(await propose(stack, UNKNOWN, editor, body()), 404, "not-found")
        anonymous = await stack.client.post(f"{GLOSSARY}/folders/{chain.team}/terms", json=body())
        assert anonymous.status_code == 401

        # An archived folder is read-only.
        archived = await stack.identity.post(
            f"/api/v1/identity/folders/{chain.project}/archive", headers=bearer(stack.admin_token)
        )
        assert archived.status_code == 200, archived.text
        assert_problem(await propose(stack, chain.team, editor, body()), 409, "folder-archived")
