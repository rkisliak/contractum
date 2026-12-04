"""The review queue, its capped count and the review page data.

A Data Steward lists the pending proposals of their folders and the folders below, oldest first,
never their own and never another Organization's. The Global admin lists every pending proposal,
their own flagged ``own``. A proposal that lowers the classification is listed for a steward,
flagged ``classification_lowered``. Callers without approve rights (editors, readers) get an empty
page and ``{"pending": 0}``, never a 403. The summary counts the same set, capped at 100, and no
answer carries any other count.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
QUEUE = "/review-queue"
SUMMARY = "/review-queue/summary"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
ITEM_KEYS = {
    "version_id",
    "term_id",
    "name",
    "version",
    "base_version",
    "computed_change",
    "flags",
    "folder_id",
    "proposed_by",
    "proposed_at",
}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": f"What {name} means to the business.",
        "logical_type": "string",
        "classification": "confidential",
        "pii": True,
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


async def walk(stack: Any, token: str, limit: int) -> list[dict[str, Any]]:
    """Every item of the caller's queue, page by page."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(50):
        params: dict[str, Any] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        page = await ok(get(stack, QUEUE, token, params))
        assert set(page) == {"items", "next_cursor"}  # no total, no count
        assert len(page["items"]) <= limit
        items.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return items
    raise AssertionError("the cursor never ended")


async def pending(stack: Any, token: str) -> int:
    summary = await ok(get(stack, SUMMARY, token))
    assert set(summary) == {"pending"}  # the only count, nothing else
    count: int = summary["pending"]
    return count


@dataclass
class Person:
    token: str
    principal_id: str


@dataclass
class World:
    """Two Organizations, the people in them and the proposals they made."""

    people: dict[str, Person]
    folders: dict[str, str]
    # Name -> pending version id, in the order the proposals were made.
    proposals: dict[str, str]


async def build_world(stack: Any) -> World:
    acme = await stack.chain()
    other = await stack.chain()
    folders = {
        "acme": acme.org,
        "acme_project": acme.project,
        "acme_team": acme.team,
        "other_team": other.team,
    }
    grants = {
        "editor": ("team_editor", acme.team),
        "reader": ("team_reader", acme.team),
        "org_steward": ("data_steward", acme.org),
        "team_steward": ("data_steward", acme.team),
        "other_editor": ("team_editor", other.team),
        "other_steward": ("data_steward", other.org),
    }
    people: dict[str, Person] = {}
    for name, (role, folder) in grants.items():
        token, principal_id = stack.token(name)
        stack.grant_sql(principal_id, role, folder)
        people[name] = Person(token, principal_id)
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    people["admin"] = Person(stack.admin_token, str(me.json()["principal_id"]))

    proposals: dict[str, str] = {}

    async def propose(name: str, who: str, folder: str, **overrides: Any) -> dict[str, Any]:
        person = people[who]
        made = await ok(
            post(
                stack,
                f"/folders/{folders[folder]}/terms",
                person.token,
                term_body(name, person.principal_id, **overrides),
            ),
            201,
        )
        proposals[name] = str(made["proposal"]["id"])
        return made

    await propose("Basket", "editor", "acme_team")
    await propose("Steward Own", "org_steward", "acme_project")
    await propose("Admin Own", "admin", "acme_team")
    # A downgrade: an approved term, then a change to a lower level and PII no.
    base = await propose("Ledger", "editor", "acme_team")
    await ok(post(stack, f"/proposals/{proposals.pop('Ledger')}/approve", stack.admin_token))
    change = await ok(
        post(
            stack,
            f"/terms/{base['id']}/proposals",
            people["editor"].token,
            term_body(
                "Ledger", people["editor"].principal_id, classification="internal", pii=False
            ),
        ),
        201,
    )
    assert change["proposal"]["classification_lowered"] is True
    proposals["Ledger change"] = str(change["proposal"]["id"])
    await propose("Elsewhere", "other_editor", "other_team")
    return World(people=people, folders=folders, proposals=proposals)


async def test_each_caller_sees_exactly_the_proposals_they_may_decide(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack)
        ids = world.proposals

        def names(items: list[dict[str, Any]]) -> list[str]:
            by_id = {version_id: name for name, version_id in ids.items()}
            return [by_id[item["version_id"]] for item in items]

        # The Organization steward: the Organization and below, oldest first, never their own.
        org_items = await walk(stack, world.people["org_steward"].token, 50)
        assert names(org_items) == ["Basket", "Admin Own", "Ledger change"]
        for item in org_items:
            assert set(item) == ITEM_KEYS
            assert item["flags"]["own"] is False
        basket, _, change = org_items
        assert basket["base_version"] is None
        assert basket["version"] == "1.0"
        assert basket["computed_change"] == "new"
        assert basket["flags"]["classification_lowered"] is False
        assert basket["folder_id"] == world.folders["acme_team"]
        assert basket["proposed_by"] == world.people["editor"].principal_id
        # The downgrade is listed for the steward, flagged; only the admin may approve it.
        assert change["name"] == "Ledger"
        assert change["base_version"] == "1.0"
        assert change["version"] == "2.0"
        assert change["computed_change"] == "breaking"
        assert change["flags"] == {"own": False, "classification_lowered": True}
        times = [item["proposed_at"] for item in org_items]
        assert times == sorted(times)
        assert await pending(stack, world.people["org_steward"].token) == 3

        # The Team steward: only its Team (the Project-level proposal is above it).
        team_items = await walk(stack, world.people["team_steward"].token, 50)
        assert names(team_items) == ["Basket", "Admin Own", "Ledger change"]
        assert await pending(stack, world.people["team_steward"].token) == 3

        # The other Organization's steward sees nothing of acme.
        assert names(await walk(stack, world.people["other_steward"].token, 50)) == ["Elsewhere"]
        assert await pending(stack, world.people["other_steward"].token) == 1

        # The Global admin: everything, their own proposal flagged.
        admin_items = await walk(stack, world.people["admin"].token, 50)
        assert names(admin_items) == [
            "Basket",
            "Steward Own",
            "Admin Own",
            "Ledger change",
            "Elsewhere",
        ]
        assert [item["flags"]["own"] for item in admin_items] == [
            False,
            False,
            True,
            False,
            False,
        ]
        assert await pending(stack, world.people["admin"].token) == 5

        # Callers without approve rights: an empty page and 0, never a 403.
        for who in ("editor", "reader", "other_editor"):
            assert await walk(stack, world.people[who].token, 50) == [], who
            assert await pending(stack, world.people[who].token) == 0, who
        outsider, _ = stack.token("outsider")
        assert await walk(stack, outsider, 50) == []
        assert await pending(stack, outsider) == 0

        # A decided proposal leaves every queue.
        await ok(post(stack, f"/proposals/{ids['Basket']}/approve", stack.admin_token))
        assert names(await walk(stack, world.people["org_steward"].token, 50)) == [
            "Admin Own",
            "Ledger change",
        ]
        assert await pending(stack, world.people["org_steward"].token) == 2

        # Anonymous callers are refused before anything is read.
        for path in (QUEUE, SUMMARY):
            anonymous = await stack.client.get(f"{GLOSSARY}{path}")
            assert anonymous.status_code == 401


async def test_pages_are_keyset_pages_with_strict_cursors_and_an_outage_is_503(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack)
        admin = world.people["admin"].token
        everything = await walk(stack, admin, 50)
        for limit in (1, 2, 3):
            assert await walk(stack, admin, limit) == everything, limit

        first = await ok(get(stack, QUEUE, admin, {"limit": 2}))
        cursor = first["next_cursor"]
        assert cursor is not None
        padded = cursor + "=" * (-len(cursor) % 4)
        text = base64.urlsafe_b64decode(padded).decode()
        micros, _, version_id = text.removeprefix("p:").partition(":")
        variants = (
            cursor + "=",
            cursor[:-1],
            "%%%",
            "x" * 129,
            base64.urlsafe_b64encode(f"p:0{micros}:{version_id}".encode()).decode().rstrip("="),
            base64.urlsafe_b64encode(f"p:{micros}:{version_id.upper()}".encode())
            .decode()
            .rstrip("="),
            base64.urlsafe_b64encode(f"p:-{micros}:{version_id}".encode()).decode().rstrip("="),
            base64.urlsafe_b64encode(f"n:{version_id}:basket".encode()).decode().rstrip("="),
            base64.urlsafe_b64encode(f"v:{UNKNOWN}".encode()).decode().rstrip("="),
        )
        for bad in variants:
            response = await get(stack, QUEUE, admin, {"cursor": bad})
            assert_field_error(response, "/query/cursor")
        # A cursor is checked before the scopes, also for a caller without approve rights.
        assert_field_error(
            await get(stack, QUEUE, world.people["editor"].token, {"cursor": "%%%"}),
            "/query/cursor",
        )
        for limit in (0, 101):
            assert_field_error(await get(stack, QUEUE, admin, {"limit": limit}), "/query/limit")

        steward = world.people["org_steward"].token
        stack.identity_link.down = True
        try:
            assert_problem(await get(stack, QUEUE, steward), 503, "service-unavailable")
            assert_problem(await get(stack, SUMMARY, steward), 503, "service-unavailable")
        finally:
            stack.identity_link.down = False
        # Only the approve scopes failing is 503 too, never an untrimmed answer.
        for failing in ("glossary:approve", "glossary:approve-own"):
            with stack.flaky_authz(fail_permissions=frozenset({failing})):
                assert_problem(await get(stack, QUEUE, admin), 503, "service-unavailable")
                assert_problem(await get(stack, SUMMARY, admin), 503, "service-unavailable")


async def test_the_summary_counts_up_to_100_and_never_beyond(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        for number in range(150):
            name = f"Metric {number:03d}"
            await ok(
                post(stack, f"/folders/{chain.team}/terms", editor, term_body(name, editor_id)),
                201,
            )
        assert await pending(stack, steward) == 100
        assert await pending(stack, stack.admin_token) == 100
        # The list still pages through all 150, without a count.
        assert len(await walk(stack, steward, 100)) == 150
        assert await pending(stack, editor) == 0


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


DETAIL_KEYS = {
    "proposal",
    "base",
    "folder_id",
    "state",
    "computed_change",
    "reason_codes",
    "flags",
    "near_duplicates",
    "decision",
    "can_approve",
    "can_reject",
    "approve_blocked_reason",
}


def hints(detail: dict[str, Any]) -> tuple[bool, bool, str | None]:
    return detail["can_approve"], detail["can_reject"], detail["approve_blocked_reason"]


async def test_the_review_page_reads_everything_it_shows_from_one_checked_read(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack)
        ids = world.proposals
        people = world.people

        async def detail(name: str, who: str) -> dict[str, Any]:
            body = await ok(get(stack, f"/proposals/{ids[name]}", people[who].token))
            assert set(body) == DETAIL_KEYS
            return body

        # A change that lowers the classification, seen by a steward: diff base, verdict, flags.
        change = await detail("Ledger change", "org_steward")
        assert change["state"] == "proposed"
        assert change["proposal"]["id"] == ids["Ledger change"]
        assert change["proposal"]["classification"] == "internal"
        assert change["proposal"]["pii"] is False
        assert change["proposal"]["version"] == "2.0"
        assert change["base"]["version"] == "1.0"
        assert change["base"]["state"] == "approved"
        assert change["base"]["classification"] == "confidential"
        assert change["base"]["pii"] is True
        assert change["computed_change"] == "breaking"
        assert set(change["reason_codes"]) == {"classification_changed", "pii_changed"}
        assert change["reason_codes"] == change["proposal"]["reason_codes"]
        assert change["flags"] == {"own": False, "classification_lowered": True}
        assert change["folder_id"] == world.folders["acme_team"]
        assert change["decision"] is None
        # The steward may reject the downgrade, never approve it.
        assert hints(change) == (False, True, "downgrade")
        assert hints(await detail("Ledger change", "team_steward")) == (False, True, "downgrade")
        # The Global admin may approve it.
        assert hints(await detail("Ledger change", "admin")) == (True, True, None)

        # A new term has no base.
        basket = await detail("Basket", "org_steward")
        assert basket["base"] is None
        assert basket["computed_change"] == "new"
        assert basket["reason_codes"] == []
        assert hints(basket) == (True, True, None)

        # Own proposals: a steward may decide neither way; the Global admin may, flagged own.
        steward_own = await detail("Steward Own", "org_steward")
        assert steward_own["flags"]["own"] is True
        assert hints(steward_own) == (False, False, "own")
        admin_own = await detail("Admin Own", "admin")
        assert admin_own["flags"]["own"] is True
        assert hints(admin_own) == (True, True, None)
        assert (await detail("Admin Own", "org_steward"))["flags"]["own"] is False

        # The proposer (an editor) reads the page but may decide nothing, with no reason given.
        mine = await detail("Basket", "editor")
        assert mine["flags"]["own"] is True
        assert hints(mine) == (False, False, None)

        # Near-duplicates: visible terms of the folder chain only.
        # A proposal at the Project (made before the approval below, which would refuse it):
        # the Organization steward reads it, the Team editor does not.
        above = await ok(
            post(
                stack,
                f"/folders/{world.folders['acme_project']}/terms",
                people["org_steward"].token,
                term_body("Basket", people["org_steward"].principal_id),
            ),
            201,
        )
        approved = await ok(
            post(
                stack,
                f"/folders/{world.folders['acme_project']}/terms",
                stack.admin_token,
                term_body("Baskets", people["admin"].principal_id),
            ),
            201,
        )
        await ok(post(stack, f"/proposals/{approved['proposal']['id']}/approve", stack.admin_token))
        # The other Organization's term is outside the chain.
        await ok(
            post(
                stack,
                f"/folders/{world.folders['other_team']}/terms",
                people["other_editor"].token,
                term_body("Basket", people["other_editor"].principal_id),
            ),
            201,
        )
        seen_by_editor = (await detail("Basket", "editor"))["near_duplicates"]
        assert seen_by_editor == [
            {
                "id": approved["id"],
                "name": "Baskets",
                "folder_id": world.folders["acme_project"],
                "state": "approved",
                "reason": "same_name",
                "blocking": True,
            }
        ]
        seen_by_steward = (await detail("Basket", "org_steward"))["near_duplicates"]
        assert {(d["id"], d["state"], d["blocking"]) for d in seen_by_steward} == {
            (approved["id"], "approved", True),
            (above["id"], "proposed", False),
        }

        # Decided proposals keep their page, with the decision and no actions.
        reason = "Use the ledger wording."
        await ok(
            post(
                stack,
                f"/proposals/{ids['Admin Own']}/reject",
                people["org_steward"].token,
                {"reason": reason},
            )
        )
        rejected = await detail("Admin Own", "admin")
        assert rejected["state"] == "rejected"
        assert rejected["decision"]["by"] == people["org_steward"].principal_id
        assert rejected["decision"]["reason"] == reason
        assert rejected["decision"]["at"]
        assert hints(rejected) == (False, False, None)
        await ok(post(stack, f"/proposals/{ids['Ledger change']}/approve", stack.admin_token))
        decided = await detail("Ledger change", "org_steward")
        assert decided["state"] == "approved"
        assert decided["decision"]["by"] == people["admin"].principal_id
        assert decided["decision"]["reason"] is None
        assert decided["base"]["version"] == "1.0"
        assert decided["base"]["state"] == "superseded"
        assert hints(decided) == (False, False, None)
        await ok(
            post(stack, f"/proposals/{ids['Elsewhere']}/withdraw", people["other_editor"].token)
        )
        withdrawn = await detail("Elsewhere", "other_steward")
        assert withdrawn["state"] == "withdrawn"
        assert withdrawn["decision"] is None
        assert hints(withdrawn) == (False, False, None)


async def test_a_proposal_outside_the_read_scope_is_the_recorded_404_of_an_unknown_one(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack)
        people = world.people
        target = world.proposals["Basket"]
        outsider, outsider_id = stack.token("outsider")
        unknown = await get(stack, f"/proposals/{UNKNOWN}", outsider)
        assert_problem(unknown, 404, "not-found")
        # A reader reads the approved terms of the Team but no proposal; the other
        # Organization's steward and someone without a grant see nothing at all.
        for who, token, principal_id in (
            ("reader", people["reader"].token, people["reader"].principal_id),
            ("other_steward", people["other_steward"].token, people["other_steward"].principal_id),
            ("outsider", outsider, outsider_id),
        ):
            before = len(denials(stack, sql, principal_id))
            hidden = await get(stack, f"/proposals/{target}", token)
            assert stable(hidden) == stable(unknown), who
            rows = denials(stack, sql, principal_id)[before:]
            assert [r["detail"]["permission"] for r in rows] == ["glossary:read"], who
            assert [r["detail"]["route"] for r in rows] == [
                "/api/v1/glossary/proposals/{version_id}"
            ], who
        # The Team steward cannot read a Project-level proposal.
        above = world.proposals["Steward Own"]
        assert stable(await get(stack, f"/proposals/{above}", people["team_steward"].token)) == (
            stable(unknown)
        )
        assert_problem(await get(stack, "/proposals/not-a-uuid", outsider), 422, "validation-error")
        anonymous = await stack.client.get(f"{GLOSSARY}/proposals/{target}")
        assert anonymous.status_code == 401

        steward = people["org_steward"].token
        stack.identity_link.down = True
        try:
            assert_problem(
                await get(stack, f"/proposals/{target}", steward), 503, "service-unavailable"
            )
        finally:
            stack.identity_link.down = False
        for failing in ("glossary:read", "glossary:read-approved"):
            with stack.flaky_authz(fail_permissions=frozenset({failing})):
                response = await get(stack, f"/proposals/{target}", steward)
                assert_problem(response, 503, "service-unavailable")
