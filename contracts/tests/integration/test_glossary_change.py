"""Change proposals on approved terms: classified, numbered under the lock, approved by others.

Every change to an approved term is a new version that needs approval; the approved version never
changes. The server classifies the change (minor or breaking) against the current approved
version, the approver may raise a minor change to breaking but never lower a breaking one, and the
final number follows the current approved version. A term holds one pending proposal at a time. A
proposal that lowers the classification is flagged, and only the Global admin approves it. The
change check answers the same verdict without writing anything.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import pytest
from dc_contracts.glossary.compat import RULES

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
# Distinct markers: if any of them reaches an outbox row, content leaked into an event.
MEANING = "meaning-marker-4b1e: the identifier a customer is known by."
CHANGED_MEANING = "changed-meaning-marker-c07d: the identifier a customer keeps."
SYNONYM = "synonym-marker-2a9f"
EXAMPLE = "example-marker-e5d1"
ALLOWED = "allowed-marker-77b3"
MARKERS = ("meaning-marker-4b1e", "changed-meaning-marker-c07d", SYNONYM, EXAMPLE, ALLOWED)
CONTENT_KEYS = ("meaning", "examples", "synonyms", "allowed_values", "decision_reason")


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": MEANING,
        "synonyms": [SYNONYM, "Client Key"],
        "examples": [EXAMPLE],
        "logical_type": "string",
        "format": "uuid",
        "allowed_values": [ALLOWED, "B"],
        "unit": "id",
        "classification": "confidential",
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


def version_rows(stack: Any, sql: Sql, term_id: str) -> list[dict[str, Any]]:
    return sql(
        stack.contracts_db_url,
        "SELECT id, major, minor, state, change_type, computed_change, reason_codes, "
        "classification_lowered, base_version_id FROM glossary_term_version "
        "WHERE term_id = %s ORDER BY id",
        term_id,
    )


def assert_problem(response: httpx.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"urn:dc:problem:{slug}"
    return body


def _keys(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, inner in value.items():
            yield str(key)
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


def assert_no_content(row: dict[str, Any]) -> None:
    """No content value and no content key in the event; field names may appear as values."""
    text = json.dumps([row["before"], row["after"]])
    for marker in MARKERS:
        assert marker not in text, (marker, row["action"])
    keys = set(_keys([row["before"], row["after"]]))
    assert not keys & set(CONTENT_KEYS), (keys & set(CONTENT_KEYS), row["action"])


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


async def approved_term(
    stack: Any, folder: str, proposer: str, approver: str, body: dict[str, Any]
) -> dict[str, Any]:
    proposed = await post(stack, f"/folders/{folder}/terms", proposer, body)
    assert proposed.status_code == 201, proposed.text
    approved = await post(
        stack, f"/proposals/{proposed.json()['proposal']['id']}/approve", approver
    )
    assert approved.status_code == 200, approved.text
    term: dict[str, Any] = approved.json()
    return term


async def test_a_change_is_classified_and_numbered_from_the_current_approved_version(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        base = term_body("Customer ID", editor_id)
        term = await approved_term(stack, chain.team, editor, steward, base)
        term_id = term["id"]
        assert term["current_version"]["version"] == "1.0"
        first_id = term["current_version"]["id"]

        # The change check answers the verdict and writes nothing.
        events_before = len(outbox(stack, sql))
        rows_before = version_rows(stack, sql, term_id)
        check = await post(
            stack, f"/terms/{term_id}/change-check", editor, {**base, "meaning": CHANGED_MEANING}
        )
        assert check.status_code == 200, check.text
        assert check.json() == {
            "change": "minor",
            "reason_codes": ["meaning_changed"],
            "classification_lowered": False,
            "provisional_version": "1.1",
        }
        typed = await post(
            stack, f"/terms/{term_id}/change-check", editor, {**base, "logical_type": "integer"}
        )
        assert typed.status_code == 200, typed.text
        assert typed.json()["change"] == "breaking"
        assert typed.json()["reason_codes"] == ["logical_type_changed"]
        assert typed.json()["provisional_version"] == "2.0"
        renamed = await post(
            stack, f"/terms/{term_id}/change-check", editor, {**base, "name": "Customer Key"}
        )
        assert renamed.json()["change"] == "minor"  # a rename is minor
        assert renamed.json()["reason_codes"] == ["name_changed"]
        same = assert_problem(
            await post(stack, f"/terms/{term_id}/change-check", editor, base),
            422,
            "validation-error",
        )
        assert same["errors"][0]["pointer"] == "/body"
        # Reordered values are the same set: still no change.
        reordered = {**base, "allowed_values": ["B", ALLOWED], "synonyms": ["Client Key", SYNONYM]}
        assert_problem(
            await post(stack, f"/terms/{term_id}/proposals", editor, reordered),
            422,
            "validation-error",
        )
        assert len(outbox(stack, sql)) == events_before
        assert version_rows(stack, sql, term_id) == rows_before

        # A meaning change is a provisional minor version; the approved version stays.
        proposed = await post(
            stack, f"/terms/{term_id}/proposals", editor, {**base, "meaning": CHANGED_MEANING}
        )
        assert proposed.status_code == 201, proposed.text
        assert proposed.headers["Location"] == f"{GLOSSARY}/terms/{term_id}"
        body = proposed.json()
        assert body["state"] == "approved"
        assert body["current_version"]["id"] == first_id
        assert body["current_version"]["meaning"] == MEANING
        proposal = body["proposal"]
        assert proposal["version"] == "1.1"
        assert proposal["state"] == "proposed"
        assert proposal["computed_change"] == "minor"
        assert proposal["change_type"] == "minor"
        assert proposal["reason_codes"] == ["meaning_changed"]
        assert proposal["classification_lowered"] is False
        assert proposal["stable_url"] is None
        events = outbox(stack, sql)
        assert len(events) == events_before + 1
        event = events[-1]
        assert event["action"] == "glossary_term.version_proposed"
        assert str(event["aggregate_id"]) == term_id
        assert event["after"]["changed_fields"] == ["meaning"]
        assert set(event["after"]["changed_fields"]) <= set(RULES)
        assert event["after"]["version"]["computed_change"] == "minor"
        assert str(event["after"]["version"]["base_version_id"]) == first_id
        assert [str(i) for i in event["scope_path"]][-1] == chain.team
        assert_no_content(event)

        # While it is pending the stable address still answers the approved version.
        pinned = await get(stack, f"/terms/{term_id}/versions/1", editor)
        assert pinned.json()["version"] == "1.0"
        assert pinned.json()["meaning"] == MEANING
        assert (await get(stack, f"/terms/{term_id}", steward)).json()["proposal"]["id"] == (
            proposal["id"]
        )

        # One pending proposal per term: a second one, and its check, are refused.
        assert_problem(
            await post(stack, f"/terms/{term_id}/proposals", editor, {**base, "unit": "count"}),
            409,
            "term-has-pending-proposal",
        )
        assert_problem(
            await post(stack, f"/terms/{term_id}/change-check", editor, {**base, "unit": "x"}),
            409,
            "term-has-pending-proposal",
        )

        # Approving without a change type takes the server's verdict: 1.1.
        approved = await post(stack, f"/proposals/{proposal['id']}/approve", steward)
        assert approved.status_code == 200, approved.text
        head = approved.json()
        assert head["current_version"]["version"] == "1.1"
        assert head["current_version"]["change_type"] == "minor"
        assert head["stable_url"] == f"{GLOSSARY}/terms/{term_id}/versions/1"
        rows = {str(r["id"]): r for r in version_rows(stack, sql, term_id)}
        assert rows[first_id]["state"] == "superseded"
        assert (await get(stack, f"/terms/{term_id}/versions/1", editor)).json()["version"] == (
            "1.1"
        )
        old = await get(stack, f"/terms/{term_id}/versions/1.0", editor)
        assert old.json()["state"] == "superseded"
        assert old.json()["meaning"] == MEANING
        approve_event = outbox(stack, sql)[-1]
        assert approve_event["action"] == "glossary_term.version_approved"
        assert approve_event["after"]["current_version_id"] == proposal["id"]
        assert approve_event["after"]["version"]["minor"] == 1
        assert_no_content(approve_event)

        # A minor change raised to breaking by the approver becomes the next major: 2.0.
        current = {**base, "meaning": CHANGED_MEANING}
        raised = await post(
            stack, f"/terms/{term_id}/proposals", editor, {**current, "examples": ["E-2"]}
        )
        assert raised.status_code == 201, raised.text
        assert raised.json()["proposal"]["version"] == "1.2"
        raised_id = raised.json()["proposal"]["id"]
        decided = await post(
            stack, f"/proposals/{raised_id}/approve", steward, {"change_type": "breaking"}
        )
        assert decided.status_code == 200, decided.text
        assert decided.json()["current_version"]["version"] == "2.0"
        assert decided.json()["current_version"]["change_type"] == "breaking"
        assert decided.json()["current_version"]["computed_change"] == "minor"
        assert decided.json()["stable_url"] == f"{GLOSSARY}/terms/{term_id}/versions/2"
        assert (await get(stack, f"/terms/{term_id}/versions/1", editor)).json()["version"] == (
            "1.1"
        )
        assert (await get(stack, f"/terms/{term_id}/versions/2", editor)).json()["id"] == raised_id

        # A breaking change cannot be approved as minor; nothing changes.
        current = {**current, "examples": ["E-2"]}
        typed_change = await post(
            stack, f"/terms/{term_id}/proposals", editor, {**current, "logical_type": "integer"}
        )
        assert typed_change.status_code == 201, typed_change.text
        breaking = typed_change.json()["proposal"]
        assert breaking["version"] == "3.0"
        assert breaking["computed_change"] == "breaking"
        events_before = len(outbox(stack, sql))
        rows_before = version_rows(stack, sql, term_id)
        assert_problem(
            await post(
                stack, f"/proposals/{breaking['id']}/approve", steward, {"change_type": "minor"}
            ),
            422,
            "change-type-too-low",
        )
        assert_problem(
            await post(
                stack, f"/proposals/{breaking['id']}/approve", steward, {"change_type": "x"}
            ),
            422,
            "validation-error",
        )
        assert len(outbox(stack, sql)) == events_before
        assert version_rows(stack, sql, term_id) == rows_before
        final = await post(stack, f"/proposals/{breaking['id']}/approve", steward)
        assert final.status_code == 200, final.text
        assert final.json()["current_version"]["version"] == "3.0"
        assert final.json()["current_version"]["logical_type"] == "integer"

        # Only approved and superseded versions carry released numbers, each once.
        released = [
            (r["major"], r["minor"], r["state"])
            for r in version_rows(stack, sql, term_id)
            if r["state"] in ("approved", "superseded")
        ]
        assert released == [
            (1, 0, "superseded"),
            (1, 1, "superseded"),
            (2, 0, "superseded"),
            (3, 0, "approved"),
        ]

        # A new term has no change type to choose.
        fresh = await post(
            stack,
            f"/folders/{chain.team}/terms",
            editor,
            term_body("Order", editor_id, synonyms=["Order Key"]),
        )
        assert fresh.status_code == 201, fresh.text
        no_type = assert_problem(
            await post(
                stack,
                f"/proposals/{fresh.json()['proposal']['id']}/approve",
                steward,
                {"change_type": "minor"},
            ),
            422,
            "validation-error",
        )
        assert no_type["errors"][0]["pointer"] == "/body/change_type"


async def test_change_proposals_need_an_approved_term_and_the_proposer_rights(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        outsider, _ = stack.token("outsider")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        base = term_body("Invoice", editor_id)
        term_id = (await approved_term(stack, chain.team, editor, steward, base))["id"]
        change = {**base, "meaning": CHANGED_MEANING}
        events_before = len(outbox(stack, sql))

        # The change DTO has the new-term limits; the folder cannot be changed.
        invalid = [
            {**change, "folder_id": chain.org},
            {**change, "name": "x" * 121},
            {**change, "meaning": "m" * 2001},
            {**change, "synonyms": ["Same", "Same"]},
            {**change, "classification": "secret"},
            {**change, "pii": "no"},
            {**change, "extra": 1},
            {key: value for key, value in change.items() if key != "owner"},
        ]
        for payload in invalid:
            for path in ("proposals", "change-check"):
                assert_problem(
                    await post(stack, f"/terms/{term_id}/{path}", editor, payload),
                    422,
                    "validation-error",
                )
        no_key = assert_problem(
            await post(stack, f"/terms/{term_id}/proposals", editor, {**change, "name": "--"}),
            422,
            "validation-error",
        )
        assert no_key["errors"][0]["pointer"] == "/body/name"
        # The owner of a change must exist too.
        ghost = {**change, "owner": {"type": "user", "id": f"local:{uuid.uuid4()}"}}
        refused = assert_problem(
            await post(stack, f"/terms/{term_id}/proposals", editor, ghost),
            422,
            "validation-error",
        )
        assert refused["errors"][0]["pointer"] == "/body/owner"

        # Rights: a reader of the folder gets 403, an outsider and an unknown term the 404.
        for path in ("proposals", "change-check"):
            assert_problem(
                await post(stack, f"/terms/{term_id}/{path}", reader, change), 403, "forbidden"
            )
            assert_problem(
                await post(stack, f"/terms/{term_id}/{path}", outsider, change), 404, "not-found"
            )
            assert_problem(
                await post(stack, f"/terms/{UNKNOWN}/{path}", editor, change), 404, "not-found"
            )
            anonymous = await stack.client.post(f"{GLOSSARY}/terms/{term_id}/{path}", json=change)
            assert anonymous.status_code == 401
        assert len(outbox(stack, sql)) == events_before

        # A never-approved term with its pending proposal: one pending proposal per term.
        pending = await post(
            stack,
            f"/folders/{chain.team}/terms",
            editor,
            term_body("Cart", editor_id, synonyms=["Cart Key"]),
        )
        assert pending.status_code == 201, pending.text
        pending_id = pending.json()["id"]
        for path in ("proposals", "change-check"):
            assert_problem(
                await post(stack, f"/terms/{pending_id}/{path}", editor, change),
                409,
                "term-has-pending-proposal",
            )
        # A rejected never-approved term takes no change check; a proposal proposes it again as
        # a new term (test_glossary_lifecycle.py covers that path through the reject route).
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_term_version SET state = 'rejected' WHERE term_id = %s",
            pending_id,
        )
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_term SET state = 'rejected' WHERE id = %s",
            pending_id,
        )
        assert_problem(
            await post(stack, f"/terms/{pending_id}/change-check", editor, change),
            409,
            "term-not-approved",
        )
        cart_again = term_body("Cart", editor_id, synonyms=["Cart Key"], meaning=CHANGED_MEANING)
        again = await post(stack, f"/terms/{pending_id}/proposals", editor, cart_again)
        assert again.status_code == 201, again.text
        assert again.json()["state"] == "proposed"
        assert again.json()["proposal"]["change_type"] == "new"
        # A deprecated term cannot change.
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_term SET state = 'deprecated' WHERE id = %s",
            term_id,
        )
        for path in ("proposals", "change-check"):
            assert_problem(
                await post(stack, f"/terms/{term_id}/{path}", editor, change),
                409,
                "term-deprecated",
            )
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_term SET state = 'approved' WHERE id = %s",
            term_id,
        )
        # Only the "Cart" proposal and its proposal again.
        assert len(outbox(stack, sql)) == events_before + 2

        # An archived folder is read-only.
        archived = await stack.identity.post(
            f"/api/v1/identity/folders/{chain.project}/archive", headers=bearer(stack.admin_token)
        )
        assert archived.status_code == 200, archived.text
        for path in ("proposals", "change-check"):
            assert_problem(
                await post(stack, f"/terms/{term_id}/{path}", editor, change),
                409,
                "folder-archived",
            )


async def test_concurrent_change_proposals_leave_exactly_one_pending(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        other, other_id = stack.token("other-editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(other_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        base = term_body("Payment", editor_id)
        term_id = (await approved_term(stack, chain.team, editor, steward, base))["id"]

        attempts = (
            (editor, editor_id, "cents"),
            (other, other_id, "euros"),
            (editor, editor_id, "usd"),
        )
        answers = await asyncio.gather(
            *(
                post(
                    stack,
                    f"/terms/{term_id}/proposals",
                    token,
                    {**base, "unit": unit, "owner": {"type": "user", "id": owner}},
                )
                for token, owner, unit in attempts
            )
        )
        statuses = sorted(answer.status_code for answer in answers)
        assert statuses == [201, 409, 409], [a.text for a in answers]
        for answer in answers:
            if answer.status_code == 409:
                assert_problem(answer, 409, "term-has-pending-proposal")
        pending = [r for r in version_rows(stack, sql, term_id) if r["state"] == "proposed"]
        assert len(pending) == 1


async def test_only_a_global_admin_approves_a_lower_classification_always_flagged(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        base = term_body("Salary", editor_id, classification="confidential", pii=True)
        term_id = (await approved_term(stack, chain.team, editor, steward, base))["id"]

        # PII yes to no is a downgrade on its own; a raised level is not.
        pii_off = await post(
            stack, f"/terms/{term_id}/change-check", editor, {**base, "pii": False}
        )
        assert pii_off.json()["classification_lowered"] is True
        assert pii_off.json()["reason_codes"] == ["pii_changed"]
        raised = await post(
            stack,
            f"/terms/{term_id}/change-check",
            editor,
            {**base, "classification": "restricted"},
        )
        assert raised.json()["classification_lowered"] is False
        assert raised.json()["change"] == "breaking"

        lowered = await post(
            stack, f"/terms/{term_id}/proposals", editor, {**base, "classification": "internal"}
        )
        assert lowered.status_code == 201, lowered.text
        proposal = lowered.json()["proposal"]
        assert proposal["classification_lowered"] is True
        assert proposal["computed_change"] == "breaking"
        assert proposal["reason_codes"] == ["classification_changed"]
        proposed_event = outbox(stack, sql)[-1]
        assert proposed_event["after"]["version"]["classification_lowered"] is True
        assert proposed_event["after"]["changed_fields"] == ["classification"]

        # A Data Steward may not approve it, whatever change type it picks; nothing is written.
        events_before = len(outbox(stack, sql))
        for body in (None, {"change_type": "breaking"}):
            assert_problem(
                await post(stack, f"/proposals/{proposal['id']}/approve", steward, body),
                403,
                "classification-downgrade-refused",
            )
        assert len(outbox(stack, sql)) == events_before
        assert [r["state"] for r in version_rows(stack, sql, term_id)] == ["approved", "proposed"]

        # The Global admin approves it, flagged on the version and in the event.
        approved = await post(stack, f"/proposals/{proposal['id']}/approve", stack.admin_token)
        assert approved.status_code == 200, approved.text
        current = approved.json()["current_version"]
        assert current["version"] == "2.0"
        assert current["classification"] == "internal"
        assert current["classification_lowered"] is True
        assert current["self_approved"] is False
        row = sql(
            stack.contracts_db_url,
            "SELECT classification_lowered, state FROM glossary_term_version WHERE id = %s",
            proposal["id"],
        )[0]
        assert row == {"classification_lowered": True, "state": "approved"}
        event = outbox(stack, sql)[-1]
        assert event["action"] == "glossary_term.version_approved"
        assert event["after"]["version"]["classification_lowered"] is True
        assert_no_content(event)
