"""The term page's Versions and History tabs: who sees which versions, and an allow-listed history.

A reader of approved terms (a Team reader of an Organization term) lists the approved and
superseded versions only; a holder of glossary:read in the term's folder (the Organization's Data
Steward) also lists the proposed, rejected and withdrawn ones, with the rejection reason on the
rejected row. The history reads contracts' own outbox rows of the term (and the imports naming it)
through an allow-list: who, when, the action, the version, the change type, the flags and the
changed field names, never content. It needs glossary:read in the term's folder; anyone else gets
the 404 of an unknown term, recorded by identity as a refusal for glossary:read. Both lists use
strict keyset cursors and carry no total.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import pytest
from dc_contracts.glossary.events import (
    IMPORT_AGGREGATE,
    REVIEW_CONFIRMED,
    TERM_AGGREGATE,
    TERM_DEPRECATED,
    TERM_PROPOSED,
    VERSION_APPROVED,
    VERSION_PROPOSED,
    VERSION_REJECTED,
)
from dc_contracts.glossary.history import IMPORT_TERM_IDS_KEY

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
# Distinct markers: none of them may ever appear in a history answer.
MEANING = "meaning-marker-91d4: what a buyer asked for."
CHANGED_MEANING = "changed-meaning-marker-5e2a: what a buyer asked for and paid."
SYNONYM = "synonym-marker-0b7c"
EXAMPLE = "example-marker-c3f8"
ALLOWED = "allowed-marker-4a61"
REASON = "Use the ledger wording reason-marker-7d19"
MARKERS = (
    "meaning-marker-91d4",
    "changed-meaning-marker-5e2a",
    SYNONYM,
    EXAMPLE,
    ALLOWED,
    "reason-marker-7d19",
    "planted-marker-e6b0",
)
HISTORY_ITEM_KEYS = {
    "id",
    "occurred_at",
    "action",
    "actor",
    "version",
    "version_state",
    "term_state",
    "change_type",
    "classification",
    "pii",
    "self_approved",
    "classification_lowered",
    "changed_fields",
    "replaced_by_term_id",
    "review_by",
}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": MEANING,
        "synonyms": [f"{name} {SYNONYM}"],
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


def denials(stack: Any, sql: Sql, principal_id: str) -> list[dict[str, Any]]:
    return sql(
        stack.identity_db_url,
        "SELECT aggregate_id, detail FROM outbox WHERE aggregate_type = 'authz' "
        "AND action = 'check.denied' AND actor->>'id' = %s ORDER BY id",
        principal_id,
    )


def stable(response: httpx.Response) -> dict[str, Any]:
    body = dict(response.json())
    for volatile in ("request_id", "instance", "trace_id"):
        body.pop(volatile, None)
    return body


def assert_problem(response: httpx.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"urn:dc:problem:{slug}"
    return body


def assert_field_error(response: httpx.Response, pointer: str) -> None:
    body = assert_problem(response, 422, "validation-error")
    assert pointer in [error["pointer"] for error in body.get("errors", [])], body


async def post(
    stack: Any, path: str, token: str, body: dict[str, Any] | None = None
) -> httpx.Response:
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(token), **({} if body is None else {"json": body})
    )
    return response


async def get(
    stack: Any, path: str, token: str, params: dict[str, Any] | None = None
) -> httpx.Response:
    response: httpx.Response = await stack.client.get(
        f"{GLOSSARY}{path}", headers=bearer(token), params=params or {}
    )
    return response


async def ok(response: Any, status: int = 200) -> dict[str, Any]:
    answer: httpx.Response = await response
    assert answer.status_code == status, answer.text
    body: dict[str, Any] = answer.json()
    return body


async def walk(stack: Any, path: str, token: str, limit: int) -> list[dict[str, Any]]:
    """Every item of a keyset list, page by page."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(50):
        params: dict[str, Any] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        page = await ok(get(stack, path, token, params))
        assert set(page) == {"items", "next_cursor"}  # no total, no count
        assert len(page["items"]) <= limit
        items.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return items
    raise AssertionError("the cursor never ended")


def plant_event(
    stack: Any, sql: Sql, aggregate_type: str, aggregate_id: str, action: str, after: object
) -> None:
    """An outbox row written straight into the database (as a future event shape might)."""
    sql(
        stack.contracts_db_url,
        "INSERT INTO outbox (event_id, aggregate_type, aggregate_id, action, actor, after) "
        "VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)",
        str(uuid.uuid4()),
        aggregate_type,
        aggregate_id,
        action,
        json.dumps({"type": "user", "id": "fake:planter", "display": "planted-marker-e6b0"}),
        json.dumps(after),
    )


async def test_readers_list_released_versions_and_stewards_list_every_version(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.team_in_org(chain.org, "sib")
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        editor, editor_id = stack.token("editor")
        neighbour, neighbour_id = stack.token("neighbour")
        stack.grant_sql(author_id, "org_admin", chain.org)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(neighbour_id, "team_reader", sibling)

        body = term_body("Order", author_id)
        term = await ok(post(stack, f"/folders/{chain.org}/terms", author, body), 201)
        term_id = term["id"]
        await ok(post(stack, f"/proposals/{term['proposal']['id']}/approve", steward))
        changes = f"/terms/{term_id}/proposals"
        # 1.1: a minor change, approved, so 1.0 becomes superseded.
        first = await ok(post(stack, changes, author, {**body, "meaning": CHANGED_MEANING}), 201)
        await ok(post(stack, f"/proposals/{first['proposal']['id']}/approve", steward))
        # A rejected change (with a reason), a withdrawn change and a pending one.
        second = await ok(post(stack, changes, author, {**body, "unit": "key"}), 201)
        reject = f"/proposals/{second['proposal']['id']}/reject"
        await ok(post(stack, reject, steward, {"reason": REASON}))
        third = await ok(post(stack, changes, author, {**body, "unit": "code"}), 201)
        await ok(post(stack, f"/proposals/{third['proposal']['id']}/withdraw", author))
        await ok(post(stack, changes, author, {**body, "unit": "ref"}), 201)

        versions = f"/terms/{term_id}/versions"
        # The Team reader and the Team editor (who reads proposals only in its Team) list the
        # released versions of the Organization term, newest first, without a reason.
        for token in (reader, editor, neighbour):
            page = await ok(get(stack, versions, token))
            assert page["next_cursor"] is None
            assert [(v["version"], v["state"]) for v in page["items"]] == [
                ("1.1", "approved"),
                ("1.0", "superseded"),
            ]
            assert all(v["decision_reason"] is None for v in page["items"])
            assert page["items"][0]["meaning"] == CHANGED_MEANING
            assert page["items"][0]["stable_url"] == f"{GLOSSARY}/terms/{term_id}/versions/1"

        # The steward lists every version, newest first, with the reason on the rejected one.
        page = await ok(get(stack, versions, steward))
        rows = page["items"]
        assert [v["state"] for v in rows] == [
            "proposed",
            "withdrawn",
            "rejected",
            "approved",
            "superseded",
        ]
        assert [v["decision_reason"] for v in rows] == [None, None, REASON, None, None]
        assert [v["unit"] for v in rows[:3]] == ["ref", "code", "key"]
        assert rows[2]["decided_by"] == steward_id
        assert all(v["stable_url"] is None for v in rows[:3])

        # Pages of two give the same rows in the same order, and the last page has no cursor.
        assert [v["id"] for v in await walk(stack, versions, steward, 2)] == [v["id"] for v in rows]
        assert [v["id"] for v in await walk(stack, versions, reader, 1)] == [
            v["id"] for v in rows[3:]
        ]

        # Strict cursors and limits.
        next_cursor = (await ok(get(stack, versions, steward, {"limit": 2})))["next_cursor"]
        assert isinstance(next_cursor, str)
        for bad in (
            next_cursor + "=",
            next_cursor[:-1],
            "%%%",
            base64.urlsafe_b64encode(b"h:12").decode().rstrip("="),
            base64.urlsafe_b64encode(f"v:{UNKNOWN.upper()}".encode()).decode().rstrip("="),
            "x" * 129,
        ):
            assert_field_error(
                await get(stack, versions, steward, {"cursor": bad}), "/query/cursor"
            )
        for limit in (0, 101):
            too_far = await get(stack, versions, steward, {"limit": limit})
            assert_field_error(too_far, "/query/limit")

        # Unknown and hidden terms answer the same 404; the hidden one is recorded.
        team_body = term_body("Basket", editor_id)
        team_term = await ok(post(stack, f"/folders/{chain.team}/terms", editor, team_body), 201)
        unknown = await get(stack, f"/terms/{UNKNOWN}/versions", reader)
        assert_problem(unknown, 404, "not-found")
        before = len(denials(stack, sql, reader_id))
        hidden = await get(stack, f"/terms/{team_term['id']}/versions", reader)
        assert stable(hidden) == stable(unknown)
        rows_denied = denials(stack, sql, reader_id)[before:]
        assert [r["detail"]["permission"] for r in rows_denied] == ["glossary:read"]
        assert [r["detail"]["route"] for r in rows_denied] == [
            "/api/v1/glossary/terms/{term_id}/versions"
        ]
        # The Team editor sees its own Team's proposal in the list.
        own = await ok(get(stack, f"/terms/{team_term['id']}/versions", editor))
        assert [v["state"] for v in own["items"]] == ["proposed"]

        stack.identity_link.down = True
        try:
            assert_problem(await get(stack, versions, reader), 503, "service-unavailable")
        finally:
            stack.identity_link.down = False


async def test_history_shows_allow_listed_events_to_holders_of_glossary_read_only(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        editor, editor_id = stack.token("editor")
        stack.grant_sql(author_id, "org_admin", chain.org)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        stack.grant_sql(editor_id, "team_editor", chain.team)

        successor = await ok(
            post(stack, f"/folders/{chain.org}/terms", author, term_body("Purchase", author_id)),
            201,
        )
        await ok(post(stack, f"/proposals/{successor['proposal']['id']}/approve", steward))
        body = term_body("Order", author_id)
        term = await ok(post(stack, f"/folders/{chain.org}/terms", author, body), 201)
        term_id = term["id"]
        await ok(post(stack, f"/proposals/{term['proposal']['id']}/approve", steward))
        changed = {**body, "meaning": CHANGED_MEANING}
        change = await ok(post(stack, f"/terms/{term_id}/proposals", author, changed), 201)
        reject = f"/proposals/{change['proposal']['id']}/reject"
        await ok(post(stack, reject, steward, {"reason": REASON}))
        await ok(
            post(
                stack,
                f"/terms/{term_id}/deprecate",
                steward,
                {"replaced_by_term_id": successor["id"]},
            )
        )

        path = f"/terms/{term_id}/history"
        page = await ok(get(stack, path, steward))
        assert page["next_cursor"] is None
        items = page["items"]
        text = json.dumps(page)
        for marker in MARKERS:
            assert marker not in text, marker
        assert all(set(item) == HISTORY_ITEM_KEYS for item in items)
        assert [item["action"] for item in items] == [
            TERM_DEPRECATED,
            VERSION_REJECTED,
            VERSION_PROPOSED,
            VERSION_APPROVED,
            TERM_PROPOSED,
        ]
        assert [item["actor"] for item in items] == [
            {"type": "user", "id": steward_id},
            {"type": "user", "id": steward_id},
            {"type": "user", "id": author_id},
            {"type": "user", "id": steward_id},
            {"type": "user", "id": author_id},
        ]
        deprecated, rejected, proposed_change, approved, proposed = items
        assert deprecated["term_state"] == "deprecated"
        assert deprecated["replaced_by_term_id"] == successor["id"]
        assert deprecated["version"] is None
        assert deprecated["version_state"] is None
        assert rejected["version_state"] == "rejected"
        assert rejected["term_state"] == "approved"
        assert proposed_change["version"] == "1.1"
        assert proposed_change["change_type"] == "minor"
        assert proposed_change["changed_fields"] == ["meaning"]
        assert approved["version"] == "1.0"
        assert approved["version_state"] == "approved"
        assert approved["self_approved"] is False
        assert approved["classification_lowered"] is False
        assert approved["classification"] == "internal"
        assert approved["pii"] is False
        assert approved["review_by"] is not None
        assert proposed["term_state"] == "proposed"
        assert proposed["change_type"] == "new"
        assert proposed["changed_fields"] == []

        # An event carrying keys outside the allow-list (or values of the wrong type) shows only
        # the allow-listed, well-typed ones; an import naming the term is part of its history.
        plant_event(
            stack,
            sql,
            TERM_AGGREGATE,
            term_id,
            REVIEW_CONFIRMED,
            {
                "state": "deprecated",
                "meaning": "planted-marker-e6b0",
                "decision_reason": "planted-marker-e6b0",
                "review_by": "2030-01-31",
                "changed_fields": ["unit", 7, "x" * 65],
                "version": {
                    "major": 9,
                    "minor": True,
                    "pii": "yes",
                    "examples": ["planted-marker-e6b0"],
                    "classification": "planted-marker-e6b0-" + "x" * 64,
                },
            },
        )
        plant_event(
            stack,
            sql,
            IMPORT_AGGREGATE,
            str(uuid.uuid4()),
            "glossary_import.completed",
            {"count": 2, IMPORT_TERM_IDS_KEY: [successor["id"], term_id]},
        )
        # Rows of other terms and imports that do not name the term never appear.
        plant_event(stack, sql, TERM_AGGREGATE, successor["id"], REVIEW_CONFIRMED, {})
        plant_event(
            stack,
            sql,
            IMPORT_AGGREGATE,
            str(uuid.uuid4()),
            "glossary_import.completed",
            {"count": 1, IMPORT_TERM_IDS_KEY: [successor["id"]]},
        )
        page = await ok(get(stack, path, steward))
        text = json.dumps(page)
        for marker in MARKERS:
            assert marker not in text, marker
        items = page["items"]
        assert [item["action"] for item in items[:2]] == [
            "glossary_import.completed",
            REVIEW_CONFIRMED,
        ]
        assert len(items) == 7
        imported, planted = items[0], items[1]
        assert {k: v for k, v in imported.items() if k not in ("id", "occurred_at")} == {
            "action": "glossary_import.completed",
            "actor": {"type": "user", "id": "fake:planter"},
            "version": None,
            "version_state": None,
            "term_state": None,
            "change_type": None,
            "classification": None,
            "pii": None,
            "self_approved": None,
            "classification_lowered": None,
            "changed_fields": [],
            "replaced_by_term_id": None,
            "review_by": None,
        }
        assert planted["term_state"] == "deprecated"
        assert planted["review_by"] == "2030-01-31"
        assert planted["changed_fields"] == ["unit"]
        assert planted["version"] is None  # minor was not a number
        assert planted["pii"] is None
        assert planted["classification"] is None

        # Keyset pages, newest first, strict cursors and limits.
        assert [i["id"] for i in await walk(stack, path, steward, 2)] == [i["id"] for i in items]
        next_cursor = (await ok(get(stack, path, steward, {"limit": 3})))["next_cursor"]
        assert isinstance(next_cursor, str)
        for bad in (
            next_cursor + "A",
            base64.urlsafe_b64encode(b"h:0").decode().rstrip("="),
            base64.urlsafe_b64encode(b"h:012").decode().rstrip("="),
            base64.urlsafe_b64encode(b"h:-4").decode().rstrip("="),
            base64.urlsafe_b64encode(f"v:{UNKNOWN}".encode()).decode().rstrip("="),
            "not a cursor",
        ):
            assert_field_error(await get(stack, path, steward, {"cursor": bad}), "/query/cursor")
        for limit in (0, 101):
            assert_field_error(await get(stack, path, steward, {"limit": limit}), "/query/limit")

        # A reader of the term, and an editor who reads proposals only in its Team, get the
        # 404 of an unknown term, recorded under glossary:read at the term's folder.
        unknown = await get(stack, f"/terms/{UNKNOWN}/history", steward)
        assert_problem(unknown, 404, "not-found")
        assert (await get(stack, f"/terms/{term_id}", reader)).status_code == 200
        for token, principal_id in ((reader, reader_id), (editor, editor_id)):
            before = len(denials(stack, sql, principal_id))
            refused = await get(stack, path, token)
            assert stable(refused) == stable(unknown)
            rows = denials(stack, sql, principal_id)[before:]
            assert [str(r["aggregate_id"]) for r in rows] == [chain.org]
            assert [r["detail"]["permission"] for r in rows] == ["glossary:read"]
            assert [r["detail"]["route"] for r in rows] == [
                "/api/v1/glossary/terms/{term_id}/history"
            ]

        stack.identity_link.down = True
        try:
            assert_problem(await get(stack, path, steward), 503, "service-unavailable")
        finally:
            stack.identity_link.down = False
