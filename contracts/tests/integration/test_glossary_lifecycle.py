"""The decision side of a term's life: reject with a reason, withdraw, propose again, deprecate.

A pending proposal ends in exactly one decision. An approver rejects it with a required reason,
which is stored on the version for the proposer and never put into the audit event; its proposer
withdraws it. A rejected or withdrawn term that was never approved can be proposed again on the
same term id, and a rejected or withdrawn change frees the term's one pending slot. An approved
term can only be deprecated: terminal, optionally naming an approved successor the caller can see,
still answering at its stable address. No route deletes a term. Every write leaves exactly one
outbox event with the matching action.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import pytest
from dc_contracts.glossary.events import (
    PROPOSAL_WITHDRAWN,
    TERM_DEPRECATED,
    TERM_PROPOSED,
    VERSION_APPROVED,
    VERSION_PROPOSED,
    VERSION_REJECTED,
)

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
# Distinct markers: if any of them reaches an outbox row, content leaked into an event.
MEANING = "meaning-marker-a81c: the identifier a customer is known by."
SYNONYM = "synonym-marker-3d0e"
EXAMPLE = "example-marker-6f42"
ALLOWED = "allowed-marker-b917"
REASON = "Use the CRM wording reason-marker-0c5d"
MARKERS = ("meaning-marker-a81c", SYNONYM, EXAMPLE, ALLOWED, "reason-marker-0c5d")
CONTENT_KEYS = ("meaning", "examples", "synonyms", "allowed_values", "decision_reason", "reason")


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
        "pii": False,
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


def version_row(stack: Any, sql: Sql, version_id: str) -> dict[str, Any]:
    rows = sql(
        stack.contracts_db_url,
        "SELECT id, term_id, major, minor, state, change_type, decided_by, decided_at, "
        "decision_reason FROM glossary_term_version WHERE id = %s",
        version_id,
    )
    assert len(rows) == 1
    return rows[0]


def term_row(stack: Any, sql: Sql, term_id: str) -> dict[str, Any]:
    rows = sql(
        stack.contracts_db_url,
        "SELECT id, state, name, current_version_id, latest_version_id, deprecated_at, "
        "deprecated_by, replaced_by_term_id FROM glossary_term WHERE id = %s",
        term_id,
    )
    assert len(rows) == 1
    return rows[0]


def assert_problem(response: httpx.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"urn:dc:problem:{slug}"
    return body


def assert_field_error(response: httpx.Response, pointer: str) -> None:
    body = assert_problem(response, 422, "validation-error")
    pointers = [error["pointer"] for error in body.get("errors", [])]
    assert pointer in pointers, body


def assert_no_content(row: dict[str, Any]) -> None:
    text = json.dumps([row["before"], row["after"]])
    for marker in MARKERS:
        assert marker not in text, (marker, row["action"])
    for key in CONTENT_KEYS:
        assert f'"{key}"' not in text, (key, row["action"])


def new_events(stack: Any, sql: Sql, since: int) -> list[dict[str, Any]]:
    return outbox(stack, sql)[since:]


async def post(
    stack: Any, path: str, token: str, body: dict[str, Any] | None = None
) -> httpx.Response:
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(token), **({} if body is None else {"json": body})
    )
    return response


async def get(stack: Any, path: str, token: str) -> httpx.Response:
    response: httpx.Response = await stack.client.get(f"{GLOSSARY}{path}", headers=bearer(token))
    return response


async def proposed_term(
    stack: Any, folder: str, proposer: str, body: dict[str, Any]
) -> dict[str, Any]:
    response = await post(stack, f"/folders/{folder}/terms", proposer, body)
    assert response.status_code == 201, response.text
    term: dict[str, Any] = response.json()
    return term


async def approved_term(
    stack: Any, folder: str, proposer: str, approver: str, body: dict[str, Any]
) -> dict[str, Any]:
    proposed = await proposed_term(stack, folder, proposer, body)
    approved = await post(stack, f"/proposals/{proposed['proposal']['id']}/approve", approver)
    assert approved.status_code == 200, approved.text
    term: dict[str, Any] = approved.json()
    return term


async def test_a_rejection_needs_a_reason_and_the_term_can_be_proposed_again(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        term = await proposed_term(stack, chain.team, editor, term_body("Customer ID", editor_id))
        term_id, version_id = term["id"], term["proposal"]["id"]
        reject = f"/proposals/{version_id}/reject"

        # The reason is required, 1 to 1000 characters, and nothing is written without it.
        assert_field_error(await post(stack, reject, steward), "/body")
        assert_field_error(await post(stack, reject, steward, {"reason": ""}), "/body/reason")
        assert_field_error(await post(stack, reject, steward, {"reason": "   "}), "/body/reason")
        assert_field_error(
            await post(stack, reject, steward, {"reason": "x" * 1001}), "/body/reason"
        )
        assert_field_error(
            await post(stack, reject, steward, {"reason": "bell\x07"}), "/body/reason"
        )
        assert_field_error(
            await post(stack, reject, steward, {"reason": "ok", "extra": 1}), "/body/extra"
        )
        assert version_row(stack, sql, version_id)["state"] == "proposed"

        events_before = len(outbox(stack, sql))
        rejected = await post(stack, reject, steward, {"reason": f"  {REASON}\nSee the CRM.  "})
        assert rejected.status_code == 200, rejected.text
        answer = rejected.json()
        assert answer["state"] == "rejected"
        assert answer["current_version"] is None
        assert answer["proposal"] is None
        row = version_row(stack, sql, version_id)
        assert row["state"] == "rejected"
        assert row["decided_by"] == steward_id
        assert row["decided_at"] is not None
        assert row["decision_reason"] == f"{REASON}\nSee the CRM."
        assert term_row(stack, sql, term_id)["state"] == "rejected"
        events = new_events(stack, sql, events_before)
        assert [e["action"] for e in events] == [VERSION_REJECTED]
        assert events[0]["after"]["state"] == "rejected"
        assert events[0]["after"]["version"]["state"] == "rejected"
        assert events[0]["before"]["state"] == "proposed"
        assert_no_content(events[0])

        # A decided proposal takes no second decision.
        assert_problem(
            await post(stack, reject, steward, {"reason": "again"}), 409, "term-proposal-decided"
        )
        assert_problem(
            await post(stack, f"/proposals/{version_id}/approve", steward),
            409,
            "term-proposal-decided",
        )
        assert_problem(
            await post(stack, f"/proposals/{version_id}/withdraw", editor),
            409,
            "term-proposal-decided",
        )
        # The no-write change check is for approved terms only.
        assert_problem(
            await post(
                stack, f"/terms/{term_id}/change-check", editor, term_body("Client ID", editor_id)
            ),
            409,
            "term-not-approved",
        )

        # Proposing again keeps the term id; the new version is a new-term proposal.
        events_before = len(outbox(stack, sql))
        again = await post(
            stack, f"/terms/{term_id}/proposals", editor, term_body("Client ID", editor_id)
        )
        assert again.status_code == 201, again.text
        assert again.headers["location"] == f"{GLOSSARY}/terms/{term_id}"
        body = again.json()
        assert body["id"] == term_id
        assert body["state"] == "proposed"
        assert body["name"] == "Client ID"
        assert body["current_version"] is None
        proposal = body["proposal"]
        assert proposal["id"] != version_id
        assert (proposal["version"], proposal["change_type"], proposal["state"]) == (
            "1.0",
            "new",
            "proposed",
        )
        events = new_events(stack, sql, events_before)
        assert [e["action"] for e in events] == [TERM_PROPOSED]
        assert events[0]["before"]["state"] == "rejected"
        assert events[0]["after"]["state"] == "proposed"
        assert_no_content(events[0])
        # Search finds it by the new name.
        found = await get(stack, "/terms?q=client&state=any", steward)
        assert [item["id"] for item in found.json()["items"]] == [term_id]
        # The rejected version keeps its reason.
        assert version_row(stack, sql, version_id)["decision_reason"] == f"{REASON}\nSee the CRM."

        approved = await post(stack, f"/proposals/{proposal['id']}/approve", steward)
        assert approved.status_code == 200, approved.text
        assert approved.json()["current_version"]["version"] == "1.0"
        assert approved.json()["state"] == "approved"


async def test_a_rejected_change_frees_the_slot_and_leaves_the_term_approved(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        base = term_body("Order ID", editor_id)
        term = await approved_term(stack, chain.team, editor, steward, base)
        term_id, current_id = term["id"], term["current_version"]["id"]
        change = await post(stack, f"/terms/{term_id}/proposals", editor, {**base, "unit": "x"})
        assert change.status_code == 201, change.text
        change_id = change.json()["proposal"]["id"]

        events_before = len(outbox(stack, sql))
        rejected = await post(stack, f"/proposals/{change_id}/reject", steward, {"reason": REASON})
        assert rejected.status_code == 200, rejected.text
        assert rejected.json()["state"] == "approved"
        assert rejected.json()["current_version"]["id"] == current_id
        assert term_row(stack, sql, term_id)["current_version_id"] is not None
        assert version_row(stack, sql, change_id)["state"] == "rejected"
        assert version_row(stack, sql, current_id)["state"] == "approved"
        events = new_events(stack, sql, events_before)
        assert [e["action"] for e in events] == [VERSION_REJECTED]
        assert_no_content(events[0])
        # The stable address still answers the approved version.
        assert (await get(stack, f"/terms/{term_id}/versions/1", editor)).json()["id"] == (
            current_id
        )

        # The pending slot is free again.
        again = await post(stack, f"/terms/{term_id}/proposals", editor, {**base, "unit": "y"})
        assert again.status_code == 201, again.text
        assert again.json()["proposal"]["change_type"] == "breaking"


async def test_only_the_proposer_withdraws_a_pending_proposal(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        other, other_id = stack.token("other-editor")
        steward, steward_id = stack.token("steward")
        outsider, _ = stack.token("outsider")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(other_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        body = term_body("Invoice ID", editor_id)
        # The owner check accepts the caller itself; the fake issuer's users are not in identity.
        other_body = {**body, "owner": {"type": "user", "id": other_id}}
        term = await proposed_term(stack, chain.team, editor, body)
        term_id, version_id = term["id"], term["proposal"]["id"]
        withdraw = f"/proposals/{version_id}/withdraw"

        events_before = len(outbox(stack, sql))
        assert_problem(await post(stack, withdraw, other), 403, "proposal-not-yours")
        assert_problem(await post(stack, withdraw, steward), 403, "proposal-not-yours")
        assert_problem(await post(stack, withdraw, stack.admin_token), 403, "proposal-not-yours")
        assert_problem(await post(stack, withdraw, outsider), 404, "not-found")
        assert_problem(
            await post(stack, f"/proposals/{UNKNOWN}/withdraw", editor), 404, "not-found"
        )
        assert len(outbox(stack, sql)) == events_before
        assert version_row(stack, sql, version_id)["state"] == "proposed"

        withdrawn = await post(stack, withdraw, editor)
        assert withdrawn.status_code == 200, withdrawn.text
        assert withdrawn.json()["state"] == "withdrawn"
        row = version_row(stack, sql, version_id)
        assert row["state"] == "withdrawn"
        assert row["decided_by"] is None
        assert row["decision_reason"] is None
        assert term_row(stack, sql, term_id)["state"] == "withdrawn"
        events = new_events(stack, sql, events_before)
        assert [e["action"] for e in events] == [PROPOSAL_WITHDRAWN]
        assert events[0]["after"]["version"]["state"] == "withdrawn"
        assert_no_content(events[0])
        assert_problem(await post(stack, withdraw, editor), 409, "term-proposal-decided")
        assert_problem(
            await post(stack, f"/proposals/{version_id}/reject", steward, {"reason": "late"}),
            409,
            "term-proposal-decided",
        )

        # Proposed again on the same id, approved, then a change is withdrawn: the term stays
        # approved and takes the next proposal.
        again = await post(stack, f"/terms/{term_id}/proposals", other, {**other_body, "unit": "n"})
        assert again.status_code == 201, again.text
        assert again.json()["state"] == "proposed"
        assert again.json()["proposal"]["proposed_by"] == other_id
        approved = await post(
            stack, f"/proposals/{again.json()['proposal']['id']}/approve", steward
        )
        assert approved.status_code == 200, approved.text
        assert_problem(
            await post(stack, f"/proposals/{again.json()['proposal']['id']}/withdraw", other),
            409,
            "term-proposal-decided",
        )
        change = await post(
            stack, f"/terms/{term_id}/proposals", editor, {**body, "unit": "n", "pii": True}
        )
        assert change.status_code == 201, change.text
        change_id = change.json()["proposal"]["id"]
        assert_problem(
            await post(stack, f"/terms/{term_id}/proposals", other, {**other_body, "unit": "m"}),
            409,
            "term-has-pending-proposal",
        )
        assert_problem(
            await post(stack, f"/proposals/{change_id}/withdraw", other), 403, "proposal-not-yours"
        )
        events_before = len(outbox(stack, sql))
        taken_back = await post(stack, f"/proposals/{change_id}/withdraw", editor)
        assert taken_back.status_code == 200, taken_back.text
        assert taken_back.json()["state"] == "approved"
        assert taken_back.json()["current_version"]["version"] == "1.0"
        assert version_row(stack, sql, change_id)["state"] == "withdrawn"
        assert [e["action"] for e in new_events(stack, sql, events_before)] == [PROPOSAL_WITHDRAWN]
        next_one = await post(
            stack, f"/terms/{term_id}/proposals", other, {**other_body, "unit": "m"}
        )
        assert next_one.status_code == 201, next_one.text
        assert [e["action"] for e in new_events(stack, sql, events_before)] == [
            PROPOSAL_WITHDRAWN,
            VERSION_PROPOSED,
        ]


async def test_an_approved_term_is_only_deprecated_and_keeps_its_address(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        elsewhere = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        old = await approved_term(
            stack, chain.team, editor, steward, term_body("Old ID", editor_id)
        )
        new = await approved_term(
            stack,
            chain.team,
            editor,
            steward,
            term_body("New ID", editor_id, synonyms=[f"{SYNONYM} new"]),
        )
        pending = await proposed_term(
            stack,
            chain.team,
            editor,
            term_body("Draft ID", editor_id, synonyms=[f"{SYNONYM} draft"]),
        )
        far_steward, far_steward_id = stack.token("far-steward")
        stack.grant_sql(far_steward_id, "data_steward", elsewhere.org)
        hidden = await approved_term(
            stack,
            elsewhere.team,
            far_steward,
            stack.admin_token,
            term_body("Hidden ID", far_steward_id),
        )
        old_id = old["id"]
        deprecate = f"/terms/{old_id}/deprecate"

        events_before = len(outbox(stack, sql))
        # Only holders of glossary:deprecate: an editor reads the folder (403), a reader too.
        assert_problem(await post(stack, deprecate, editor), 403, "forbidden")
        assert_problem(await post(stack, deprecate, reader), 404, "not-found")
        assert_problem(await post(stack, f"/terms/{UNKNOWN}/deprecate", steward), 404, "not-found")
        # Only an approved term.
        assert_problem(
            await post(stack, f"/terms/{pending['id']}/deprecate", steward),
            409,
            "term-not-approved",
        )
        # The successor is another approved term the caller can see; every other answer is one
        # 422, so a hidden term looks like a missing one.
        for successor in (old_id, UNKNOWN, pending["id"], hidden["id"]):
            assert_field_error(
                await post(stack, deprecate, steward, {"replaced_by_term_id": successor}),
                "/body/replaced_by_term_id",
            )
        assert_field_error(
            await post(stack, deprecate, steward, {"replaced_by_term_id": "nope"}),
            "/body/replaced_by_term_id",
        )
        # Not while a change waits for its decision.
        change = await post(
            stack, f"/terms/{old_id}/proposals", editor, term_body("Old ID", editor_id, unit="k")
        )
        assert change.status_code == 201, change.text
        assert_problem(await post(stack, deprecate, steward), 409, "term-has-pending-proposal")
        assert (
            await post(stack, f"/proposals/{change.json()['proposal']['id']}/withdraw", editor)
        ).status_code == 200
        assert [e["action"] for e in new_events(stack, sql, events_before)] == [
            VERSION_PROPOSED,
            PROPOSAL_WITHDRAWN,
        ]

        events_before = len(outbox(stack, sql))
        done = await post(stack, deprecate, steward, {"replaced_by_term_id": new["id"]})
        assert done.status_code == 200, done.text
        assert done.json()["state"] == "deprecated"
        assert done.json()["current_version"]["version"] == "1.0"
        row = term_row(stack, sql, old_id)
        assert row["state"] == "deprecated"
        assert row["deprecated_at"] is not None
        assert row["deprecated_by"] == steward_id
        assert str(row["replaced_by_term_id"]) == new["id"]
        events = new_events(stack, sql, events_before)
        assert [e["action"] for e in events] == [TERM_DEPRECATED]
        assert events[0]["before"]["state"] == "approved"
        assert events[0]["after"]["state"] == "deprecated"
        assert events[0]["after"]["replaced_by_term_id"] == new["id"]
        assert_no_content(events[0])

        # Deprecating again changes nothing and records nothing.
        twice = await post(stack, deprecate, steward)
        assert twice.status_code == 200, twice.text
        assert twice.json()["state"] == "deprecated"
        assert len(outbox(stack, sql)) == events_before + 1
        assert str(term_row(stack, sql, old_id)["replaced_by_term_id"]) == new["id"]

        # The stable address and the term keep answering; the term takes no change.
        for token in (reader, editor, steward):
            version = await get(stack, f"/terms/{old_id}/versions/1", token)
            assert version.status_code == 200, version.text
            assert version.json()["term_state"] == "deprecated"
            assert (await get(stack, f"/terms/{old_id}", token)).json()["state"] == "deprecated"
        assert_problem(
            await post(
                stack,
                f"/terms/{old_id}/proposals",
                editor,
                term_body("Old ID", editor_id, unit="z"),
            ),
            409,
            "term-deprecated",
        )
        listed = await get(stack, "/terms?state=deprecated", reader)
        assert [item["id"] for item in listed.json()["items"]] == [old_id]

        # A deprecated successor is refused too, and the body is optional.
        assert (
            await post(stack, f"/terms/{new['id']}/deprecate", stack.admin_token)
        ).status_code == (200)
        third = await approved_term(
            stack,
            chain.team,
            editor,
            steward,
            term_body("Third", editor_id, synonyms=[f"{SYNONYM} third"]),
        )
        assert_field_error(
            await post(
                stack,
                f"/terms/{third['id']}/deprecate",
                steward,
                {"replaced_by_term_id": new["id"]},
            ),
            "/body/replaced_by_term_id",
        )

        # No route deletes a term.
        for path in (f"/terms/{old_id}", f"/terms/{pending['id']}"):
            deleted = await stack.client.delete(f"{GLOSSARY}{path}", headers=bearer(steward))
            assert deleted.status_code == 405, deleted.text
        assert term_row(stack, sql, old_id)["state"] == "deprecated"


async def test_every_write_lands_once_with_its_own_action(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        events_before = len(outbox(stack, sql))
        term = await proposed_term(stack, chain.team, editor, term_body("Ledger", editor_id))
        await post(stack, f"/proposals/{term['proposal']['id']}/reject", steward, {"reason": "r"})
        again = await post(
            stack, f"/terms/{term['id']}/proposals", editor, term_body("Ledger", editor_id)
        )
        await post(stack, f"/proposals/{again.json()['proposal']['id']}/withdraw", editor)
        third = await post(
            stack, f"/terms/{term['id']}/proposals", editor, term_body("Ledger", editor_id)
        )
        await post(stack, f"/proposals/{third.json()['proposal']['id']}/approve", steward)
        await post(stack, f"/terms/{term['id']}/deprecate", steward)
        events = new_events(stack, sql, events_before)
        assert [e["action"] for e in events] == [
            TERM_PROPOSED,
            VERSION_REJECTED,
            TERM_PROPOSED,
            PROPOSAL_WITHDRAWN,
            TERM_PROPOSED,
            VERSION_APPROVED,
            TERM_DEPRECATED,
        ]
        for event in events:
            assert event["aggregate_type"] == "glossary_term"
            assert str(event["aggregate_id"]) == term["id"]
            assert [str(f) for f in event["scope_path"]][-1] == chain.team
            assert_no_content(event)


async def test_writes_never_confirm_a_proposal_the_caller_may_not_see(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        reader, reader_id = stack.token("reader")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        base = term_body("Hidden ID", editor_id)
        pending = await proposed_term(stack, chain.team, editor, base)
        released = await approved_term(
            stack, chain.team, editor, steward, term_body("Seen ID", editor_id)
        )
        change = await post(
            stack,
            f"/terms/{released['id']}/proposals",
            editor,
            term_body("Seen ID", editor_id, unit="x"),
        )
        assert change.status_code == 201, change.text

        assert (await get(stack, f"/terms/{pending['id']}", reader)).status_code == 404
        hidden: list[tuple[str, dict[str, Any] | None]] = [
            (f"/terms/{pending['id']}/proposals", base),
            (f"/terms/{pending['id']}/change-check", base),
            (f"/proposals/{pending['proposal']['id']}/withdraw", None),
            (f"/proposals/{change.json()['proposal']['id']}/withdraw", None),
        ]
        for path, body in hidden:
            assert_problem(await post(stack, path, reader, body), 404, "not-found")
        # A term the reader does see still answers 403 to a write.
        assert_problem(
            await post(stack, f"/terms/{released['id']}/change-check", reader, base),
            403,
            "forbidden",
        )
