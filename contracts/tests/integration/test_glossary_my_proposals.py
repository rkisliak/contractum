"""A proposer's own lists: My proposals and the in-app notices of decisions.

My proposals lists every version the caller proposed, newest first, with its state, the
rejection reason of a rejected one and whether it may still be withdrawn; nobody else's. The
notices are the caller's proposals someone else approved or rejected in the last 30 days that the
caller has not dismissed, newest decision first. Dismissing hides one notice for the caller only,
twice is the same as once, and it writes no audit event. Nothing is sent by e-mail.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
MINE = "/my-proposals"
NOTICES = "/notices"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
PROPOSAL_KEYS = {
    "version_id",
    "term_id",
    "name",
    "version",
    "base_version",
    "computed_change",
    "change_type",
    "folder_id",
    "state",
    "term_state",
    "proposed_at",
    "decided_by",
    "decided_at",
    "rejection_reason",
    "withdrawable",
}
NOTICE_KEYS = {
    "version_id",
    "term_id",
    "name",
    "version",
    "folder_id",
    "outcome",
    "decided_by",
    "decided_at",
    "reason",
}
REASON = "Use the ledger wording instead."


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": f"What {name} means to the business.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }
    body.update(overrides)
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


def stable(response: httpx.Response) -> dict[str, Any]:
    body = dict(response.json())
    for volatile in ("request_id", "instance", "trace_id"):
        body.pop(volatile, None)
    return body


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


async def walk(stack: Any, path: str, token: str, limit: int = 50) -> list[dict[str, Any]]:
    """Every item of one of the caller's lists, page by page."""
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


def outbox_size(stack: Any, sql: Sql) -> int:
    return int(sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"])


@dataclass
class Person:
    token: str
    principal_id: str


@dataclass
class World:
    people: dict[str, Person]
    folder: str
    # Name -> version id, and name -> term id.
    versions: dict[str, str]
    terms: dict[str, str]


async def build_world(stack: Any) -> World:
    acme = await stack.chain()
    other = await stack.chain()
    people: dict[str, Person] = {}
    for name, (role, folder) in {
        "editor": ("team_editor", acme.team),
        "steward": ("data_steward", acme.org),
        "other_editor": ("team_editor", other.team),
    }.items():
        token, principal_id = stack.token(name)
        stack.grant_sql(principal_id, role, folder)
        people[name] = Person(token, principal_id)
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    people["admin"] = Person(stack.admin_token, str(me.json()["principal_id"]))
    versions: dict[str, str] = {}
    terms: dict[str, str] = {}

    async def propose(label: str, who: str, folder: str, name: str | None = None) -> str:
        person = people[who]
        made = await ok(
            post(
                stack,
                f"/folders/{folder}/terms",
                person.token,
                term_body(name or label, person.principal_id),
            ),
            201,
        )
        versions[label] = str(made["proposal"]["id"])
        terms[label] = str(made["id"])
        return versions[label]

    editor = people["editor"]
    # Approved by the Global admin.
    await propose("Account", "editor", acme.team)
    await ok(post(stack, f"/proposals/{versions['Account']}/approve", stack.admin_token))
    # Rejected by the steward, with a reason.
    await propose("Basket", "editor", acme.team)
    await ok(
        post(
            stack,
            f"/proposals/{versions['Basket']}/reject",
            people["steward"].token,
            {"reason": REASON},
        )
    )
    # A pending change of the approved term.
    change = await ok(
        post(
            stack,
            f"/terms/{terms['Account']}/proposals",
            editor.token,
            term_body("Account", editor.principal_id, classification="confidential"),
        ),
        201,
    )
    versions["Account change"] = str(change["proposal"]["id"])
    terms["Account change"] = terms["Account"]
    # Withdrawn by the editor.
    await propose("Cart", "editor", acme.team)
    await ok(post(stack, f"/proposals/{versions['Cart']}/withdraw", editor.token))
    # Someone else's proposal, decided.
    await propose("Elsewhere", "other_editor", other.team)
    await ok(post(stack, f"/proposals/{versions['Elsewhere']}/approve", stack.admin_token))
    # The Global admin approves their own proposal: not a notice.
    await propose("Self", "admin", acme.team)
    await ok(post(stack, f"/proposals/{versions['Self']}/approve", stack.admin_token))
    return World(people=people, folder=acme.team, versions=versions, terms=terms)


async def test_my_proposals_lists_every_proposal_of_the_caller_newest_first(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack)
        people, versions = world.people, world.versions
        by_id = {version_id: label for label, version_id in versions.items()}

        mine = await walk(stack, MINE, people["editor"].token)
        assert [by_id[item["version_id"]] for item in mine] == [
            "Cart",
            "Account change",
            "Basket",
            "Account",
        ]
        for item in mine:
            assert set(item) == PROPOSAL_KEYS
            assert item["folder_id"] == world.folder
        cart, change, basket, account = mine
        assert (cart["state"], cart["term_state"], cart["withdrawable"]) == (
            "withdrawn",
            "withdrawn",
            False,
        )
        assert cart["decided_by"] is None
        assert cart["rejection_reason"] is None
        assert change["state"] == "proposed"
        assert change["withdrawable"] is True
        assert change["term_state"] == "approved"
        assert (change["base_version"], change["version"]) == ("1.0", "2.0")
        assert change["computed_change"] == "breaking"
        assert change["term_id"] == world.terms["Account"]
        assert basket["state"] == "rejected"
        assert basket["withdrawable"] is False
        assert basket["rejection_reason"] == REASON
        assert basket["decided_by"] == people["steward"].principal_id
        assert basket["base_version"] is None
        assert basket["computed_change"] == "new"
        assert account["state"] == "approved"
        assert account["rejection_reason"] is None
        assert account["decided_by"] == people["admin"].principal_id
        assert account["decided_at"] is not None
        assert (account["name"], account["version"]) == ("Account", "1.0")
        for limit in (1, 2, 3):
            assert await walk(stack, MINE, people["editor"].token, limit) == mine, limit

        # Nobody sees anyone else's proposals.
        others = await walk(stack, MINE, people["other_editor"].token)
        assert [by_id[item["version_id"]] for item in others] == ["Elsewhere"]
        assert await walk(stack, MINE, people["steward"].token) == []
        outsider, _ = stack.token("outsider")
        assert await walk(stack, MINE, outsider) == []

        # Withdrawing the change ends it in the list too.
        await ok(
            post(stack, f"/proposals/{versions['Account change']}/withdraw", people["editor"].token)
        )
        again = await walk(stack, MINE, people["editor"].token)
        assert [(i["state"], i["withdrawable"]) for i in again][1] == ("withdrawn", False)

        anonymous = await stack.client.get(f"{GLOSSARY}{MINE}")
        assert anonymous.status_code == 401


async def test_notices_show_recent_decisions_by_others_until_dismissed(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack)
        people, versions = world.people, world.versions
        editor = people["editor"].token
        by_id = {version_id: label for label, version_id in versions.items()}

        notices = await walk(stack, NOTICES, editor)
        # Newest decision first: the rejection came after the approval. The withdrawn and the
        # pending proposals have no decision.
        assert [by_id[item["version_id"]] for item in notices] == ["Basket", "Account"]
        for item in notices:
            assert set(item) == NOTICE_KEYS
            assert item["folder_id"] == world.folder
        basket, account = notices
        assert basket["outcome"] == "rejected"
        assert basket["reason"] == REASON
        assert basket["decided_by"] == people["steward"].principal_id
        assert basket["version"] == "1.0"
        assert basket["name"] == "Basket"
        assert account["outcome"] == "approved"
        assert account["reason"] is None
        assert account["decided_by"] == people["admin"].principal_id
        assert account["term_id"] == world.terms["Account"]
        assert basket["decided_at"] >= account["decided_at"]
        assert await walk(stack, NOTICES, editor, 1) == notices

        # Other callers see only the decisions on their own proposals made by someone else.
        others = await walk(stack, NOTICES, people["other_editor"].token)
        assert [by_id[item["version_id"]] for item in others] == ["Elsewhere"]
        assert await walk(stack, NOTICES, stack.admin_token) == []  # "Self" was their own call
        assert await walk(stack, NOTICES, people["steward"].token) == []

        # An approved version that was superseded since still reads as an approval.
        await ok(post(stack, f"/proposals/{versions['Account change']}/approve", stack.admin_token))
        after_change = await walk(stack, NOTICES, editor)
        assert [by_id[item["version_id"]] for item in after_change] == [
            "Account change",
            "Basket",
            "Account",
        ]
        assert [item["outcome"] for item in after_change] == ["approved", "rejected", "approved"]

        # Dismissing: for the caller only, idempotent, and without an audit event.
        events_before = outbox_size(stack, sql)
        dismissed = await ok(post(stack, f"/notices/{versions['Basket']}/dismiss", editor))
        assert dismissed == {"version_id": versions["Basket"], "dismissed": True}
        assert await ok(post(stack, f"/notices/{versions['Basket']}/dismiss", editor)) == dismissed
        assert outbox_size(stack, sql) == events_before
        rows = sql(
            stack.contracts_db_url,
            "SELECT principal_id, created_by FROM glossary_notice_dismissal WHERE version_id = %s",
            versions["Basket"],
        )
        principal = people["editor"].principal_id
        assert rows == [{"principal_id": principal, "created_by": principal}]
        assert [by_id[i["version_id"]] for i in await walk(stack, NOTICES, editor)] == [
            "Account change",
            "Account",
        ]
        # The proposal itself is untouched: still listed, still rejected.
        mine = {i["version_id"]: i for i in await walk(stack, MINE, editor)}
        assert mine[versions["Basket"]]["state"] == "rejected"

        # A decision older than 30 days is no longer a notice.
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_term_version SET decided_at = now() - interval '31 days' "
            "WHERE id = %s RETURNING id",
            versions["Account"],
        )
        assert [by_id[i["version_id"]] for i in await walk(stack, NOTICES, editor)] == [
            "Account change"
        ]

        # Not a notice of the caller's: the uniform 404, nothing stored.
        unknown = await post(stack, f"/notices/{UNKNOWN}/dismiss", editor)
        assert_problem(unknown, 404, "not-found")
        for token, version_id in (
            (people["other_editor"].token, versions["Basket"]),  # someone else's proposal
            (editor, versions["Elsewhere"]),  # someone else's proposal
            (people["steward"].token, versions["Basket"]),  # the decider is not the proposer
            (editor, versions["Cart"]),  # withdrawn: nobody decided
        ):
            refused = await post(stack, f"/notices/{version_id}/dismiss", token)
            assert stable(refused) == stable(unknown)
        assert_problem(
            await post(stack, "/notices/not-a-uuid/dismiss", editor), 422, "validation-error"
        )
        count = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM glossary_notice_dismissal")
        assert count == [{"n": 1}]
        assert outbox_size(stack, sql) == events_before

        anonymous = await stack.client.get(f"{GLOSSARY}{NOTICES}")
        assert anonymous.status_code == 401
        anonymous = await stack.client.post(f"{GLOSSARY}/notices/{versions['Basket']}/dismiss")
        assert anonymous.status_code == 401


async def test_a_read_only_token_cannot_dismiss_and_the_cursors_are_strict(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack)
        versions = world.versions
        # A read-only token is refused by the gate, before the version is even read.
        created = await stack.identity.post(
            "/api/v1/identity/pats",
            json={
                "name": f"notices-{uuid.uuid4().hex[:6]}",
                "expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                "read_only": True,
            },
            headers=bearer(stack.admin_token),
        )
        assert created.status_code == 201, created.text
        read_only = str(created.json()["token"])
        assert_problem(
            await post(stack, f"/notices/{versions['Self']}/dismiss", read_only), 403, "forbidden"
        )
        # Reading is allowed with the same token.
        await ok(get(stack, NOTICES, read_only))
        await ok(get(stack, MINE, read_only))

        editor = world.people["editor"].token

        def encoded(raw: str) -> str:
            return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")

        first = await ok(get(stack, MINE, editor, {"limit": 1}))
        mine_cursor = first["next_cursor"]
        assert mine_cursor is not None
        version_id = base64.urlsafe_b64decode(mine_cursor + "=" * (-len(mine_cursor) % 4)).decode()
        assert version_id.startswith("m:")
        version_id = version_id.removeprefix("m:")
        for bad in (
            mine_cursor + "=",
            mine_cursor[:-1],
            "%%%",
            "x" * 129,
            encoded(f"m:{version_id.upper()}"),
            encoded(f"o:2030-01-01:{version_id}"),
            encoded(f"v:{version_id}"),
        ):
            assert_field_error(await get(stack, MINE, editor, {"cursor": bad}), "/query/cursor")

        notice_page = await ok(get(stack, NOTICES, editor, {"limit": 1}))
        notice_cursor = notice_page["next_cursor"]
        assert notice_cursor is not None
        text = base64.urlsafe_b64decode(notice_cursor + "=" * (-len(notice_cursor) % 4)).decode()
        micros, _, notice_id = text.removeprefix("d:").partition(":")
        for bad in (
            notice_cursor + "=",
            "%%%",
            encoded(f"d:0{micros}:{notice_id}"),
            encoded(f"d:-{micros}:{notice_id}"),
            encoded(f"d:{micros}:{notice_id.upper()}"),
            encoded(f"p:{micros}:{notice_id}"),
            encoded(f"m:{notice_id}"),
        ):
            assert_field_error(await get(stack, NOTICES, editor, {"cursor": bad}), "/query/cursor")
        for path in (MINE, NOTICES):
            for limit in (0, 101):
                assert_field_error(await get(stack, path, editor, {"limit": limit}), "/query/limit")
