"""Review-by dates: the overdue list and "Confirm still valid".

An approved term past its review date (UTC) appears in the overdue list of its owner (the owner
user, or a member of the owner group) and of the Data Stewards of its folder and above, most
overdue first; never for anyone else, never a deprecated term and never a term the caller could
not open. It stays readable and resolvable. Confirming it moves the review date (12 months from
today by default, or a chosen future date) without a new version and records one
``glossary_term.review_confirmed`` event. Only the owner, an owner-group member, a steward of the
folder or the Global admin may confirm; a read-only token never may.

The clock is frozen on a leap day, so "12 months later" lands on the clamped 28 February.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from dc_contracts.api import glossary as glossary_api

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
OVERDUE = "/overdue"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
TODAY = date(2032, 2, 29)
# Twelve months after a leap day: the end of the month clamps to 28 February.
TWELVE_MONTHS_LATER = date(2033, 2, 28)
ITEM_KEYS = {
    "term_id",
    "name",
    "folder_id",
    "version",
    "owner",
    "review_by",
    "days_overdue",
    "is_owner",
    "last_confirmed_at",
    "last_confirmed_by",
}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner: dict[str, str]) -> dict[str, Any]:
    return {
        "name": name,
        "meaning": f"What {name} means to the business.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": owner,
    }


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


async def walk(stack: Any, token: str, limit: int = 50) -> list[dict[str, Any]]:
    """Every item of the caller's overdue list, page by page."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(50):
        params: dict[str, Any] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        page = await ok(get(stack, OVERDUE, token, params))
        assert set(page) == {"items", "next_cursor"}  # no total, no count
        assert len(page["items"]) <= limit
        items.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return items
    raise AssertionError("the cursor never ended")


async def pat(stack: Any, *, read_only: bool) -> str:
    """A personal access token of the Global admin."""
    created = await stack.identity.post(
        "/api/v1/identity/pats",
        json={
            "name": f"review-{uuid.uuid4().hex[:6]}",
            "expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
            "read_only": read_only,
        },
        headers=bearer(stack.admin_token),
    )
    assert created.status_code == 201, created.text
    return str(created.json()["token"])


def events(stack: Any, sql: Sql, term_id: str) -> list[str]:
    rows = sql(
        stack.contracts_db_url,
        "SELECT action FROM outbox WHERE aggregate_type = 'glossary_term' "
        "AND aggregate_id = %s ORDER BY id",
        term_id,
    )
    return [str(row["action"]) for row in rows]


def version_count(stack: Any, sql: Sql, term_id: str) -> int:
    rows = sql(
        stack.contracts_db_url,
        "SELECT count(*) AS n FROM glossary_term_version WHERE term_id = %s",
        term_id,
    )
    return int(rows[0]["n"])


def denials(stack: Any, sql: Sql, principal_id: str) -> list[dict[str, Any]]:
    return sql(
        stack.identity_db_url,
        "SELECT detail FROM outbox WHERE aggregate_type = 'authz' "
        "AND action = 'check.denied' AND actor->>'id' = %s ORDER BY id",
        principal_id,
    )


@dataclass
class Person:
    token: str
    principal_id: str


@dataclass
class World:
    people: dict[str, Person]
    folders: dict[str, str]
    terms: dict[str, str]  # name -> term id
    group_id: str


async def build_world(stack: Any, sql: Sql) -> World:
    acme = await stack.chain()
    other = await stack.chain()
    folders = {"acme_org": acme.org, "acme_team": acme.team, "other_team": other.team}
    grants = {
        # A fake user is only a known owner when it proposes for itself, so it can propose here.
        "owner": ("team_editor", acme.team),
        "member": ("team_reader", acme.team),
        "reader": ("team_reader", acme.team),
        "editor": ("team_editor", acme.team),
        "org_steward": ("data_steward", acme.org),
        "team_steward": ("data_steward", acme.team),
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
    group_id = await stack.local_group(acme.org, "term-owners")
    stack.group_member_sql(group_id, people["member"].principal_id)

    def user(who: str) -> dict[str, str]:
        return {"type": "user", "id": people[who].principal_id}

    group = {"type": "local_group", "id": group_id}
    terms: dict[str, str] = {}

    async def approved(name: str, folder: str, owner: str, review_by: date) -> str:
        """Proposed by ``owner`` for itself (or by the admin for the group), then approved."""
        proposer = people["admin"] if owner == "group" else people[owner]
        made = await ok(
            post(
                stack,
                f"/folders/{folders[folder]}/terms",
                proposer.token,
                term_body(name, group if owner == "group" else user(owner)),
            ),
            201,
        )
        await ok(post(stack, f"/proposals/{made['proposal']['id']}/approve", stack.admin_token))
        sql(
            stack.contracts_db_url,
            "UPDATE glossary_term SET review_by = %s WHERE id = %s RETURNING id",
            review_by,
            made["id"],
        )
        terms[name] = str(made["id"])
        return str(made["id"])

    await approved("Alpha", "acme_team", "owner", TODAY - timedelta(days=2))
    await approved("Beta", "acme_team", "group", TODAY - timedelta(days=1))
    await approved("Gamma", "acme_org", "admin", TODAY - timedelta(days=5))
    # Due today: not overdue yet.
    await approved("Delta", "acme_team", "owner", TODAY)
    # Deprecated: never overdue.
    epsilon = await approved("Epsilon", "acme_team", "owner", TODAY - timedelta(days=9))
    await ok(post(stack, f"/terms/{epsilon}/deprecate", stack.admin_token))
    # Owned by "owner", in an Organization the owner can no longer read.
    grant = stack.grant_sql(people["owner"].principal_id, "team_editor", other.team)
    await approved("Hidden", "other_team", "owner", TODAY - timedelta(days=3))
    sql(stack.identity_db_url, "DELETE FROM role_assignments WHERE id = %s", grant)
    # A proposal that was never approved.
    pending = await ok(
        post(
            stack,
            f"/folders/{folders['acme_team']}/terms",
            stack.admin_token,
            term_body("Pending", user("admin")),
        ),
        201,
    )
    terms["Pending"] = str(pending["id"])
    return World(people=people, folders=folders, terms=terms, group_id=group_id)


@pytest.fixture
def frozen_today(monkeypatch: pytest.MonkeyPatch) -> date:
    monkeypatch.setattr("dc_contracts.api.glossary.utc_today", lambda: TODAY)
    return TODAY


async def test_the_overdue_list_shows_owners_and_stewards_their_terms_most_overdue_first(
    make_stack: MakeStack, sql: Sql, frozen_today: date
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack, sql)
        people, terms = world.people, world.terms
        by_id = {term_id: name for name, term_id in terms.items()}

        async def names(who: str) -> list[str]:
            return [by_id[item["term_id"]] for item in await walk(stack, people[who].token)]

        # The owner user: their visible overdue term only (Delta is due today, Epsilon is
        # deprecated, Hidden is in a folder they cannot read).
        owner_items = await walk(stack, people["owner"].token)
        assert [by_id[i["term_id"]] for i in owner_items] == ["Alpha"]
        alpha = owner_items[0]
        assert set(alpha) == ITEM_KEYS
        assert alpha["days_overdue"] == 2
        assert alpha["review_by"] == (TODAY - timedelta(days=2)).isoformat()
        assert alpha["is_owner"] is True
        assert alpha["owner"] == {"type": "user", "id": people["owner"].principal_id}
        assert alpha["version"] == "1.0"
        assert alpha["folder_id"] == world.folders["acme_team"]
        assert alpha["name"] == "Alpha"
        assert alpha["last_confirmed_at"] is None
        assert alpha["last_confirmed_by"] is None

        # A member of the owner group.
        member_items = await walk(stack, people["member"].token)
        assert [by_id[i["term_id"]] for i in member_items] == ["Beta"]
        assert member_items[0]["is_owner"] is True
        assert member_items[0]["owner"] == {"type": "local_group", "id": world.group_id}

        # Stewards of the folder and above: every overdue term there, most overdue first. The
        # Team steward does not steward the Organization-level Gamma.
        assert await names("org_steward") == ["Gamma", "Alpha", "Beta"]
        assert await names("team_steward") == ["Alpha", "Beta"]
        steward_items = await walk(stack, people["org_steward"].token)
        assert [i["is_owner"] for i in steward_items] == [False, False, False]
        assert [i["days_overdue"] for i in steward_items] == [5, 2, 1]

        # The Global admin stewards everything and owns Gamma.
        admin_items = await walk(stack, people["admin"].token)
        assert [by_id[i["term_id"]] for i in admin_items] == ["Gamma", "Hidden", "Alpha", "Beta"]
        assert [i["is_owner"] for i in admin_items] == [True, False, False, False]
        for limit in (1, 2, 3):
            assert await walk(stack, people["admin"].token, limit) == admin_items, limit

        # The other Organization's steward: only the term there (owned by someone else).
        assert await names("other_steward") == ["Hidden"]
        # Nobody else: an unrelated editor and reader, outsiders.
        for who in ("editor", "reader"):
            assert await names(who) == [], who
        outsider, _ = stack.token("outsider")
        assert await walk(stack, outsider) == []

        # Overdue changes nothing else: the term reads and resolves as before.
        term = await ok(get(stack, f"/terms/{terms['Alpha']}", people["reader"].token))
        assert term["state"] == "approved"
        await ok(get(stack, f"/terms/{terms['Alpha']}/versions/1", people["reader"].token))
        listed = await ok(get(stack, "/terms", people["reader"].token, {"q": "Alpha"}))
        assert [(i["name"], i["overdue"]) for i in listed["items"]] == [("Alpha", True)]

        anonymous = await stack.client.get(f"{GLOSSARY}{OVERDUE}")
        assert anonymous.status_code == 401


async def test_the_overdue_cursor_is_strict_and_an_outage_is_503(
    make_stack: MakeStack, sql: Sql, frozen_today: date
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack, sql)
        admin = world.people["admin"].token
        first = await ok(get(stack, OVERDUE, admin, {"limit": 1}))
        cursor = first["next_cursor"]
        assert cursor is not None
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        assert text.startswith("o:")
        day, _, term_id = text.removeprefix("o:").partition(":")

        def encoded(raw: str) -> str:
            return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")

        for bad in (
            cursor + "=",
            cursor[:-1],
            "%%%",
            "x" * 129,
            encoded(f"o:{day}:{term_id.upper()}"),
            encoded(f"o:{day.replace('-', '')}:{term_id}"),
            encoded(f"o:2032-02-30:{term_id}"),
            encoded(f"m:{term_id}"),
            encoded(f"v:{UNKNOWN}"),
        ):
            assert_field_error(await get(stack, OVERDUE, admin, {"cursor": bad}), "/query/cursor")
        for limit in (0, 101):
            assert_field_error(await get(stack, OVERDUE, admin, {"limit": limit}), "/query/limit")

        steward = world.people["org_steward"].token
        stack.identity_link.down = True
        try:
            assert_problem(await get(stack, OVERDUE, steward), 503, "service-unavailable")
        finally:
            stack.identity_link.down = False
        for failing in ("glossary:approve", "glossary:read-approved", "glossary:read"):
            with stack.flaky_authz(fail_permissions=frozenset({failing})):
                assert_problem(await get(stack, OVERDUE, steward), 503, "service-unavailable")
        with stack.flaky_authz(fail_grantees=True):
            assert_problem(await get(stack, OVERDUE, steward), 503, "service-unavailable")


async def test_owners_group_members_and_stewards_confirm_a_term_without_a_new_version(
    make_stack: MakeStack, sql: Sql, frozen_today: date
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack, sql)
        people, terms = world.people, world.terms
        alpha = terms["Alpha"]
        before_events = events(stack, sql, alpha)
        versions = version_count(stack, sql, alpha)

        # The owner confirms: 12 months from today (clamped), no new version, one event.
        confirmed = await ok(post(stack, f"/terms/{alpha}/confirm", people["owner"].token))
        assert confirmed["review_by"] == TWELVE_MONTHS_LATER.isoformat()
        assert confirmed["state"] == "approved"
        assert confirmed["current_version"]["version"] == "1.0"
        assert confirmed["last_confirmed_by"] == people["owner"].principal_id
        assert confirmed["last_confirmed_at"] is not None
        assert version_count(stack, sql, alpha) == versions
        assert events(stack, sql, alpha) == [*before_events, "glossary_term.review_confirmed"]
        row = sql(
            stack.contracts_db_url,
            "SELECT before, after, actor FROM outbox WHERE aggregate_id = %s "
            "AND action = 'glossary_term.review_confirmed'",
            alpha,
        )[0]
        assert row["before"]["review_by"] == (TODAY - timedelta(days=2)).isoformat()
        assert row["after"]["review_by"] == TWELVE_MONTHS_LATER.isoformat()
        assert row["actor"]["id"] == people["owner"].principal_id
        # The term left the owner's and the stewards' overdue lists.
        assert await walk(stack, people["owner"].token) == []
        steward_names = [i["term_id"] for i in await walk(stack, people["org_steward"].token)]
        assert alpha not in steward_names
        # The history shows the confirmation with the new date.
        history = await ok(get(stack, f"/terms/{alpha}/history", people["org_steward"].token))
        newest = history["items"][0]
        assert newest["action"] == "glossary_term.review_confirmed"
        assert newest["review_by"] == TWELVE_MONTHS_LATER.isoformat()

        # A member of the owner group confirms with a chosen date.
        chosen = (TODAY + timedelta(days=30)).isoformat()
        by_member = await ok(
            post(
                stack,
                f"/terms/{terms['Beta']}/confirm",
                people["member"].token,
                {"review_by": chosen},
            )
        )
        assert by_member["review_by"] == chosen
        assert by_member["last_confirmed_by"] == people["member"].principal_id
        # Today itself is allowed.
        today_only = await ok(
            post(
                stack,
                f"/terms/{terms['Beta']}/confirm",
                people["member"].token,
                {"review_by": TODAY.isoformat()},
            )
        )
        assert today_only["review_by"] == TODAY.isoformat()

        # A steward of the folder confirms a term they do not own; so does the Global admin.
        gamma = await ok(
            post(stack, f"/terms/{terms['Gamma']}/confirm", people["org_steward"].token)
        )
        assert gamma["review_by"] == TWELVE_MONTHS_LATER.isoformat()
        assert gamma["last_confirmed_by"] == people["org_steward"].principal_id
        await ok(post(stack, f"/terms/{terms['Delta']}/confirm", people["team_steward"].token))
        await ok(post(stack, f"/terms/{terms['Hidden']}/confirm", stack.admin_token))
        assert events(stack, sql, terms["Gamma"])[-1] == "glossary_term.review_confirmed"


async def test_everyone_else_is_refused_and_the_state_and_date_are_checked(
    make_stack: MakeStack, sql: Sql, frozen_today: date
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack, sql)
        people, terms = world.people, world.terms
        alpha = terms["Alpha"]
        before = events(stack, sql, alpha)

        # Callers who see the term but neither own nor steward it: 403.
        for who in ("editor", "reader", "member"):
            refused = await post(stack, f"/terms/{alpha}/confirm", people[who].token)
            body = assert_problem(refused, 403, "forbidden")
            assert "owner" in body["detail"], who
        # The Team steward does not steward the Organization-level term, but sees it.
        assert_problem(
            await post(stack, f"/terms/{terms['Gamma']}/confirm", people["team_steward"].token),
            403,
            "forbidden",
        )
        assert events(stack, sql, alpha) == before

        # Callers who cannot see the term: the uniform 404 of an unknown one, recorded.
        unknown = await post(stack, f"/terms/{UNKNOWN}/confirm", people["owner"].token)
        assert_problem(unknown, 404, "not-found")
        outsider, outsider_id = stack.token("outsider")
        for token, principal_id, term_id in (
            (outsider, outsider_id, alpha),
            (people["other_steward"].token, people["other_steward"].principal_id, alpha),
            # The owner of a term in a folder they cannot read.
            (people["owner"].token, people["owner"].principal_id, terms["Hidden"]),
        ):
            mark = len(denials(stack, sql, principal_id))
            hidden = await post(stack, f"/terms/{term_id}/confirm", token)
            assert stable(hidden) == stable(unknown)
            rows = denials(stack, sql, principal_id)[mark:]
            assert [r["detail"]["permission"] for r in rows] == ["glossary:read-approved"]
            assert [r["detail"]["route"] for r in rows] == [
                "/api/v1/glossary/terms/{term_id}/confirm"
            ]

        # Only an approved term can be confirmed.
        for name in ("Pending", "Epsilon"):
            assert_problem(
                await post(stack, f"/terms/{terms[name]}/confirm", stack.admin_token),
                409,
                "term-not-approved",
            )

        # The date: today or later, as YYYY-MM-DD text, and nothing else in the body.
        owner = people["owner"].token
        yesterday = (TODAY - timedelta(days=1)).isoformat()
        assert_field_error(
            await post(stack, f"/terms/{alpha}/confirm", owner, {"review_by": yesterday}),
            "/body/review_by",
        )
        for bad in ({"review_by": 20330101}, {"review_by": "2033-02-30"}, {"reason": "x"}):
            response = await post(stack, f"/terms/{alpha}/confirm", owner, bad)
            assert_problem(response, 422, "validation-error")
        assert events(stack, sql, alpha) == before

        # A read-only token never confirms, even its owner's own term; a full token confirms
        # as the owner, but a steward's authority needs an interactive sign-in.
        read_only = await pat(stack, read_only=True)
        assert_problem(
            await post(stack, f"/terms/{terms['Gamma']}/confirm", read_only), 403, "forbidden"
        )
        full = await pat(stack, read_only=False)
        await ok(post(stack, f"/terms/{terms['Gamma']}/confirm", full))
        assert_problem(
            await post(stack, f"/terms/{alpha}/confirm", full), 403, "interactive-session-required"
        )

        anonymous = await stack.client.post(f"{GLOSSARY}/terms/{alpha}/confirm")
        assert anonymous.status_code == 401

        stack.identity_link.down = True
        try:
            assert_problem(
                await post(stack, f"/terms/{alpha}/confirm", owner), 503, "service-unavailable"
            )
        finally:
            stack.identity_link.down = False
        with stack.flaky_authz(fail_grantees=True):
            assert_problem(
                await post(stack, f"/terms/{alpha}/confirm", owner), 503, "service-unavailable"
            )
        with stack.flaky_authz(fail_permissions=frozenset({"glossary:approve"})):
            assert_problem(
                await post(stack, f"/terms/{alpha}/confirm", people["org_steward"].token),
                503,
                "service-unavailable",
            )
        assert events(stack, sql, alpha) == before


async def test_an_owner_who_loses_the_term_before_the_lock_does_not_confirm_it(
    make_stack: MakeStack, sql: Sql, frozen_today: date, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack, sql)
        owner = world.people["owner"]
        alpha = world.terms["Alpha"]
        read_grantees = glossary_api._grantees

        async def approve_in_between(request: Any) -> frozenset[tuple[str, str]]:
            found = await read_grantees(request)
            # A change is proposed and approved after the owner was matched.
            change = await ok(
                post(
                    stack,
                    f"/terms/{alpha}/proposals",
                    owner.token,
                    {
                        **term_body("Alpha", {"type": "user", "id": owner.principal_id}),
                        "unit": "x",
                    },
                ),
                201,
            )
            await ok(
                post(stack, f"/proposals/{change['proposal']['id']}/approve", stack.admin_token)
            )
            return found

        monkeypatch.setattr(glossary_api, "_grantees", approve_in_between)
        assert_problem(await post(stack, f"/terms/{alpha}/confirm", owner.token), 403, "forbidden")
        assert "glossary_term.review_confirmed" not in events(stack, sql, alpha)
