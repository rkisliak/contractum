"""Abbreviation lists: the built-in list for everyone, one list per Organization, and search.

Everyone who can list terms reads the built-in list and the lists of the Organizations they read
terms in, never another Organization's list. A Data Steward of an Organization adds and removes
its short forms (one audit event each); a short form already in the list or in the built-in list
is 409 ``abbreviation-exists``. A folder that is not an Organization has no list (the uniform 404).

Search expands each term with its own Organization's list plus the built-in list only: once Acme
adds "rmt" for "remittance", "rmt" finds Acme's "Remittance" in the next request and never a
Globex or ROOT term. "rmt" shares too few trigrams with "remittance" to match it by typo
tolerance, so only the abbreviation key can find it.
"""

from __future__ import annotations

import asyncio
import base64
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from dc_odcs.terms import BUILTIN_ABBREVIATIONS

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
LIST = "/abbreviations"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
ITEM_KEYS = {"id", "abbr", "expansion", "source", "organization_id", "added_by", "added_at"}
BUILTIN_ROWS = sorted(BUILTIN_ABBREVIATIONS.items())


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str) -> dict[str, Any]:
    return {
        "name": name,
        "meaning": f"The {name.lower()} as the business records it.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }


def assert_problem(response: httpx.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"urn:dc:problem:{slug}"
    return body


def adds(org_id: str) -> str:
    return f"/organizations/{org_id}/abbreviations"


async def post(stack: Any, path: str, token: str | None, body: Any = None) -> httpx.Response:
    headers = {} if token is None else bearer(token)
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=headers, **({} if body is None else {"json": body})
    )
    return response


async def delete(stack: Any, path: str, token: str | None) -> httpx.Response:
    headers = {} if token is None else bearer(token)
    response: httpx.Response = await stack.client.delete(f"{GLOSSARY}{path}", headers=headers)
    return response


async def get(stack: Any, path: str, token: str, params: dict[str, Any] | None = None) -> Any:
    response: httpx.Response = await stack.client.get(
        f"{GLOSSARY}{path}", headers=bearer(token), params=params or {}
    )
    return response


async def walk(stack: Any, token: str, limit: int = 100, **params: Any) -> list[dict[str, Any]]:
    """Every row of the caller's abbreviation list, page by page."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(100):
        query: dict[str, Any] = {"limit": limit, **params}
        if cursor is not None:
            query["cursor"] = cursor
        response = await get(stack, LIST, token, query)
        assert response.status_code == 200, response.text
        page = response.json()
        assert set(page) == {"items", "next_cursor"}  # no total, no count
        assert len(page["items"]) <= limit
        items.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return items
    raise AssertionError("the cursor never ended")


def pairs(items: list[dict[str, Any]]) -> list[tuple[str, str, str | None]]:
    return [(i["abbr"], i["expansion"], i["organization_id"]) for i in items]


def builtin_pairs() -> list[tuple[str, str, str | None]]:
    return [(abbr, word, None) for abbr, word in BUILTIN_ROWS]


def merged(*extra: tuple[str, str, str]) -> list[tuple[str, str, str | None]]:
    """The built-in rows plus ``extra`` in list order: short form, built-in first, Organization."""
    rows = builtin_pairs() + list(extra)
    return sorted(
        rows, key=lambda r: (r[0].encode(), r[2] or "00000000-0000-0000-0000-000000000000")
    )


def abbreviation_events(stack: Any, sql: Sql) -> list[dict[str, Any]]:
    return sql(
        stack.contracts_db_url,
        "SELECT action, aggregate_id, scope_path::text[] AS scope, before, after FROM outbox "
        "WHERE aggregate_type = 'glossary_abbreviation' ORDER BY id",
    )


@dataclass
class World:
    tokens: dict[str, str]
    ids: dict[str, str]
    acme: Any
    globex: Any


async def build_world(stack: Any) -> World:
    acme = await stack.chain()
    globex = await stack.chain()
    grants = {
        "acme_steward": ("data_steward", acme.org),
        "team_steward": ("data_steward", acme.team),
        "acme_org_admin": ("org_admin", acme.org),
        "acme_reader": ("team_reader", acme.team),
        "acme_editor": ("team_editor", acme.team),
        "globex_steward": ("data_steward", globex.org),
        "globex_reader": ("team_reader", globex.team),
    }
    tokens: dict[str, str] = {"admin": stack.admin_token}
    ids: dict[str, str] = {}
    for name, (role, folder) in grants.items():
        token, principal_id = stack.token(name)
        stack.grant_sql(principal_id, role, folder)
        tokens[name] = token
        ids[name] = principal_id
    tokens["outsider"], ids["outsider"] = stack.token("outsider")
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    ids["admin"] = str(me.json()["principal_id"])
    return World(tokens=tokens, ids=ids, acme=acme, globex=globex)


async def test_organization_lists_are_read_inside_the_organization_and_curated_by_its_stewards(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack)
        tokens, acme, globex = world.tokens, world.acme, world.globex

        # Before any change everyone reads the 27 built-in rows only.
        for who in ("acme_reader", "outsider", "admin"):
            items = await walk(stack, tokens[who])
            assert pairs(items) == builtin_pairs(), who
        builtin = (await walk(stack, tokens["outsider"]))[0]
        assert set(builtin) == ITEM_KEYS
        assert builtin["source"] == "builtin"
        assert builtin["id"] is None
        assert builtin["added_by"] is None
        assert builtin["added_at"] is None

        # A steward of the Organization adds a short form; the word is stored normalised.
        added = await post(
            stack,
            adds(acme.org),
            tokens["acme_steward"],
            {"abbr": "rmt", "expansion": "Remittances"},
        )
        assert added.status_code == 201, added.text
        row = added.json()
        assert set(row) == ITEM_KEYS
        assert row["abbr"] == "rmt"
        assert row["expansion"] == "remittance"
        assert row["source"] == "organization"
        assert row["organization_id"] == acme.org
        assert row["added_by"] == world.ids["acme_steward"]
        assert row["added_at"]
        acme_rmt = ("rmt", "remittance", acme.org)

        events = abbreviation_events(stack, sql)
        assert [e["action"] for e in events] == ["glossary_abbreviation.added"]
        assert events[0]["aggregate_id"] == row["id"]
        assert events[0]["scope"] == [stack.root_id, acme.org]
        assert events[0]["before"] is None
        assert {k: events[0]["after"][k] for k in ("abbr", "expansion", "organization_id")} == {
            "abbr": "rmt",
            "expansion": "remittance",
            "organization_id": acme.org,
        }

        # The same short form again, or a built-in one, is refused; nothing more is recorded.
        for abbr in ("rmt", "cust", "id"):
            assert_problem(
                await post(
                    stack, adds(acme.org), tokens["acme_steward"], {"abbr": abbr, "expansion": "x"}
                ),
                409,
                "abbreviation-exists",
            )

        # Invalid bodies are 422 and never stored.
        for body in (
            {"abbr": "Rmt", "expansion": "remittance"},
            {"abbr": "toolongabbrev", "expansion": "remittance"},
            {"abbr": "r t", "expansion": "remittance"},
            {"abbr": "", "expansion": "remittance"},
            {"abbr": "pmt", "expansion": "two words"},
            {"abbr": "pmt", "expansion": "pay2"},
            {"abbr": "pmt", "expansion": "--"},
            {"abbr": "pmt", "expansion": "x" * 65},
            {"abbr": "pmt", "expansion": ""},
            {"abbr": "pmt", "expansion": "pmt"},
            {"abbr": "pmt", "expansion": "payment", "extra": 1},
            {"abbr": "pmt"},
            ["pmt", "payment"],
        ):
            response = await post(stack, adds(acme.org), tokens["acme_steward"], body)
            assert_problem(response, 422, "validation-error")
        assert len(abbreviation_events(stack, sql)) == 1

        # Only an Organization folder holds a list; other folders are the uniform 404.
        good = {"abbr": "pmt", "expansion": "payment"}
        for folder, who in (
            (acme.project, "acme_steward"),
            (acme.team, "acme_steward"),
            (acme.team, "team_steward"),
            (stack.root_id, "admin"),
            (UNKNOWN, "admin"),
        ):
            assert_problem(await post(stack, adds(folder), tokens[who], good), 404, "not-found")
        # A Team steward cannot reach its Organization's list; neither can another
        # Organization's steward, a reader or an outsider.
        for who in ("team_steward", "globex_steward", "acme_editor", "outsider"):
            assert_problem(await post(stack, adds(acme.org), tokens[who], good), 404, "not-found")
        # An Organization admin reads the folder but may not curate its glossary.
        assert_problem(
            await post(stack, adds(acme.org), tokens["acme_org_admin"], good), 403, "forbidden"
        )
        assert (await post(stack, adds(acme.org), None, good)).status_code == 401
        assert len(abbreviation_events(stack, sql)) == 1

        # Another Organization may use the same short form for its own word.
        other = await post(
            stack,
            adds(globex.org),
            tokens["globex_steward"],
            {"abbr": "rmt", "expansion": "remote"},
        )
        assert other.status_code == 201, other.text
        globex_rmt = ("rmt", "remote", globex.org)
        # The Global admin curates every Organization.
        admin_add = await post(
            stack, adds(acme.org), tokens["admin"], {"abbr": "pmt", "expansion": "payment"}
        )
        assert admin_add.status_code == 201, admin_add.text
        acme_pmt = ("pmt", "payment", acme.org)

        # Each Organization's people read their own list, never the other one.
        assert pairs(await walk(stack, tokens["acme_reader"])) == merged(acme_rmt, acme_pmt)
        assert pairs(await walk(stack, tokens["acme_steward"])) == merged(acme_rmt, acme_pmt)
        assert pairs(await walk(stack, tokens["globex_reader"])) == merged(globex_rmt)
        assert pairs(await walk(stack, tokens["outsider"])) == builtin_pairs()
        everything = await walk(stack, tokens["admin"])
        assert pairs(everything) == merged(acme_rmt, acme_pmt, globex_rmt)
        # Pages neither repeat nor skip rows.
        for limit in (1, 4, 27, 29):
            assert await walk(stack, tokens["admin"], limit) == everything, limit

        # organization_id keeps the built-in rows and that Organization's rows only; an
        # Organization the caller cannot read adds nothing.
        acme_only = await walk(stack, tokens["admin"], organization_id=acme.org)
        assert pairs(acme_only) == merged(acme_rmt, acme_pmt)
        hidden = await walk(stack, tokens["acme_reader"], organization_id=globex.org)
        assert pairs(hidden) == builtin_pairs()
        # q matches part of the short form or of the word, case-insensitively.
        assert pairs(await walk(stack, tokens["acme_reader"], q="RMT")) == [acme_rmt]
        assert pairs(await walk(stack, tokens["acme_reader"], q="ustom")) == [
            ("cust", "customer", None)
        ]
        assert await walk(stack, tokens["acme_reader"], q="zzz") == []

        # Bad parameters are 422.
        canonical = base64.urlsafe_b64encode(f"b:cust:{uuid.UUID(int=0)}".encode()).decode()
        for params in (
            {"cursor": "nope"},
            {"cursor": canonical},  # padded, so not the canonical form
            {"cursor": base64.urlsafe_b64encode(b"n:cust:x").decode().rstrip("=")},
            {"limit": 0},
            {"limit": 101},
            {"q": ""},
            {"q": "x" * 65},
            {"organization_id": "not-a-uuid"},
        ):
            assert_problem(
                await get(stack, LIST, tokens["acme_reader"], params), 422, "validation-error"
            )

        # Removal: only the Organization's own stewards, only its own rows.
        acme_rmt_id = row["id"]
        globex_rmt_id = other.json()["id"]
        removes = f"{adds(acme.org)}/{acme_rmt_id}"
        for who in ("globex_steward", "acme_reader", "outsider", "team_steward"):
            assert_problem(await delete(stack, removes, tokens[who]), 404, "not-found")
        assert_problem(await delete(stack, removes, tokens["acme_org_admin"]), 403, "forbidden")
        assert (await delete(stack, removes, None)).status_code == 401
        # Another Organization's row through Acme's list, an unknown id, a non-Organization
        # folder: the same 404.
        for path in (
            f"{adds(acme.org)}/{globex_rmt_id}",
            f"{adds(acme.org)}/{UNKNOWN}",
            f"{adds(acme.project)}/{acme_rmt_id}",
        ):
            assert_problem(await delete(stack, path, tokens["acme_steward"]), 404, "not-found")
        removed = await delete(stack, removes, tokens["acme_steward"])
        assert removed.status_code == 204, removed.text
        assert removed.content == b""
        assert_problem(await delete(stack, removes, tokens["acme_steward"]), 404, "not-found")

        events = abbreviation_events(stack, sql)
        assert [e["action"] for e in events] == [
            "glossary_abbreviation.added",
            "glossary_abbreviation.added",
            "glossary_abbreviation.added",
            "glossary_abbreviation.removed",
        ]
        removal = events[-1]
        assert removal["aggregate_id"] == acme_rmt_id
        assert removal["scope"] == [stack.root_id, acme.org]
        assert removal["after"] is None
        assert removal["before"]["abbr"] == "rmt"
        assert events[1]["scope"] == [stack.root_id, globex.org]
        assert pairs(await walk(stack, tokens["acme_reader"])) == merged(acme_pmt)
        assert pairs(await walk(stack, tokens["globex_reader"])) == merged(globex_rmt)

        # A ROOT-wide reader reads every Organization's list, except below a folder that blocks
        # inheritance.
        reader_token, reader_id = stack.token("global_reader")
        stack.grant_sql(reader_id, "global_reader", stack.root_id)
        assert pairs(await walk(stack, reader_token)) == merged(acme_pmt, globex_rmt)
        sql(
            stack.identity_db_url,
            "UPDATE folder SET block_inheritance = true WHERE id = %s RETURNING id",
            globex.org,
        )
        assert pairs(await walk(stack, reader_token)) == merged(acme_pmt)
        assert pairs(await walk(stack, tokens["globex_reader"])) == merged(globex_rmt)
        sql(
            stack.identity_db_url,
            "UPDATE folder SET block_inheritance = false WHERE id = %s RETURNING id",
            globex.org,
        )

        # An archived Organization's list is read-only.
        archived = await stack.identity.post(
            f"/api/v1/identity/folders/{globex.org}/archive", headers=bearer(stack.admin_token)
        )
        assert archived.status_code == 200, archived.text
        assert_problem(
            await post(stack, adds(globex.org), tokens["globex_steward"], good),
            409,
            "folder-archived",
        )
        assert_problem(
            await delete(stack, f"{adds(globex.org)}/{globex_rmt_id}", tokens["globex_steward"]),
            409,
            "folder-archived",
        )
        assert len(abbreviation_events(stack, sql)) == 4


async def search(stack: Any, token: str, q: str, state: str = "approved") -> list[str]:
    response = await get(stack, "/terms", token, {"q": q, "state": state, "limit": 100})
    assert response.status_code == 200, response.text
    return [item["name"] for item in response.json()["items"]]


def key_rows(stack: Any, sql: Sql, term_id: str) -> list[dict[str, Any]]:
    return sql(
        stack.contracts_db_url,
        "SELECT id::text AS id, kind, key FROM glossary_term_key WHERE term_id = %s ORDER BY id",
        term_id,
    )


async def test_an_organization_abbreviation_changes_search_inside_that_organization_only(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        world = await build_world(stack)
        tokens, ids, acme, globex = world.tokens, world.ids, world.acme, world.globex
        admin = tokens["admin"]

        async def approved(name: str, folder: str) -> str:
            made = await post(
                stack, f"/folders/{folder}/terms", admin, term_body(name, ids["admin"])
            )
            assert made.status_code == 201, made.text
            decided = await post(
                stack, f"/proposals/{made.json()['proposal']['id']}/approve", admin
            )
            assert decided.status_code == 200, decided.text
            return str(made.json()["id"])

        remittance = await approved("Remittance", acme.team)
        globex_term = await approved("Remittance Date", globex.team)
        root_term = await approved("Remittance Code", stack.root_id)
        acme_before = key_rows(stack, sql, remittance)
        others_before = {t: key_rows(stack, sql, t) for t in (globex_term, root_term)}

        # Without the abbreviation nothing finds these terms by "rmt".
        assert await search(stack, admin, "rmt") == []
        assert await search(stack, tokens["acme_reader"], "rmt") == []

        added = await post(
            stack,
            adds(acme.org),
            tokens["acme_steward"],
            {"abbr": "rmt", "expansion": "remittance"},
        )
        assert added.status_code == 201, added.text

        # The next request finds Acme's term by the abbreviation, and says so.
        response = await get(stack, "/terms", tokens["acme_reader"], {"q": "rmt"})
        assert response.status_code == 200, response.text
        items = response.json()["items"]
        assert [i["name"] for i in items] == ["Remittance"]
        assert items[0]["matched"] == {"kind": "abbreviation", "value": "rmt"}
        # Never a Globex or ROOT term (D-19: own Organization plus the built-in list only).
        assert await search(stack, admin, "rmt") == ["Remittance"]
        assert await search(stack, tokens["globex_reader"], "rmt") == []
        for term_id, rows in others_before.items():
            assert key_rows(stack, sql, term_id) == rows

        # Only Acme's abbreviation rows were rebuilt: name and synonym rows kept their ids.
        acme_after = key_rows(stack, sql, remittance)
        base = [r for r in acme_before if r["kind"] != "abbreviation"]
        assert [r for r in acme_after if r["kind"] != "abbreviation"] == base
        assert {"rmt"} <= {r["key"] for r in acme_after if r["kind"] == "abbreviation"}

        # A term proposed after the change builds its keys with the pair; so does an approval.
        made = await post(
            stack,
            f"/folders/{acme.project}/terms",
            admin,
            term_body("Remittance Region", ids["admin"]),
        )
        assert made.status_code == 201, made.text
        region = str(made.json()["id"])
        assert "rmt region" in {r["key"] for r in key_rows(stack, sql, region)}
        assert await search(stack, admin, "rmt region", state="proposed") == ["Remittance Region"]
        decided = await post(stack, f"/proposals/{made.json()['proposal']['id']}/approve", admin)
        assert decided.status_code == 200, decided.text
        assert "rmt region" in {r["key"] for r in key_rows(stack, sql, region)}
        # A ROOT term proposed now uses the built-in list only.
        root_new = await post(
            stack,
            f"/folders/{stack.root_id}/terms",
            admin,
            term_body("Remittance Note", ids["admin"]),
        )
        assert root_new.status_code == 201, root_new.text
        root_keys = {r["key"] for r in key_rows(stack, sql, str(root_new.json()["id"]))}
        assert "rmt note" not in root_keys

        # After removal the abbreviation no longer finds the term.
        removed = await delete(
            stack, f"{adds(acme.org)}/{added.json()['id']}", tokens["acme_steward"]
        )
        assert removed.status_code == 204, removed.text
        assert await search(stack, tokens["acme_reader"], "rmt") == []
        assert "rmt" not in {r["key"] for r in key_rows(stack, sql, remittance)}
        assert [r for r in key_rows(stack, sql, remittance) if r["kind"] != "abbreviation"] == base


def abbreviation_keys_by_term(stack: Any, sql: Sql, org_id: str) -> dict[str, list[str]]:
    rows = sql(
        stack.contracts_db_url,
        "SELECT k.term_id::text AS term_id, k.key FROM glossary_term_key k "
        "JOIN glossary_term t ON t.id = k.term_id "
        "WHERE t.organization_id = %s AND k.kind = 'abbreviation' ORDER BY k.key",
        org_id,
    )
    found: dict[str, list[str]] = {}
    for row in rows:
        found.setdefault(str(row["term_id"]), []).append(str(row["key"]))
    return found


# How long a term write waits after reading its Organization's list, and how long the list change
# starts after the term writes: the change then always runs inside that window.
SLOW_READ_S = 0.6
CHANGE_DELAY_S = 0.2


async def test_list_changes_and_term_writes_in_parallel_never_miss_each_other(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A list change that runs while new proposals and approvals have read the list but not yet
    written their keys still leaves every term of the Organization with the keys of the list that
    holds once they all commit: the change waits for them (or they wait for it)."""
    from dc_contracts.glossary import service

    real_read = service.organization_abbreviations

    async def slow_read(session: Any, organization_id: Any) -> dict[str, str]:
        found = await real_read(session, organization_id)
        await asyncio.sleep(SLOW_READ_S)
        return found

    monkeypatch.setattr(service, "organization_abbreviations", slow_read)

    async with make_stack() as stack:
        world = await build_world(stack)
        tokens, ids, acme = world.tokens, world.ids, world.acme
        admin = tokens["admin"]

        async def propose(name: str) -> httpx.Response:
            return await post(
                stack, f"/folders/{acme.team}/terms", admin, term_body(name, ids["admin"])
            )

        async def later(response: Any) -> httpx.Response:
            await asyncio.sleep(CHANGE_DELAY_S)
            answer: httpx.Response = await response
            return answer

        pending = []
        # Names with built-in short forms, so their terms already hold abbreviation rows.
        for name in ("Remittance Amount", "Remittance Count"):
            made = await propose(name)
            assert made.status_code == 201, made.text
            pending.append(made.json()["proposal"]["id"])

        added, *others = await asyncio.gather(
            later(
                post(
                    stack,
                    adds(acme.org),
                    tokens["acme_steward"],
                    {"abbr": "rmt", "expansion": "remittance"},
                )
            ),
            *(post(stack, f"/proposals/{p}/approve", admin) for p in pending),
        )
        assert added.status_code == 201, added.text
        assert [r.status_code for r in others] == [200, 200]
        keys = abbreviation_keys_by_term(stack, sql, acme.org)
        assert len(keys) == 2
        for term_keys in keys.values():
            assert len(term_keys) == len(set(term_keys))  # no row written twice
            assert any(key.startswith("rmt ") for key in term_keys), term_keys

        # New terms written while the list changes: here the add and then the removal.
        again, *more = await asyncio.gather(
            later(
                post(
                    stack,
                    adds(acme.org),
                    tokens["acme_steward"],
                    {"abbr": "rmd", "expansion": "remittance"},
                )
            ),
            *(propose(f"Remittance {n}") for n in ("Delta", "Epsilon")),
        )
        assert again.status_code == 201, again.text
        assert [r.status_code for r in more] == [201, 201]
        keys = abbreviation_keys_by_term(stack, sql, acme.org)
        assert len(keys) == 4
        for term_keys in keys.values():
            assert len(term_keys) == len(set(term_keys))
            assert any(key.startswith("rmd ") for key in term_keys), term_keys

        removals = [
            delete(stack, f"{adds(acme.org)}/{row.json()['id']}", tokens["acme_steward"])
            for row in (added, again)
        ]
        removed = await removals[0]
        assert removed.status_code == 204, removed.text
        removed, *more = await asyncio.gather(
            later(removals[1]),
            *(propose(f"Remittance {n}") for n in ("Eta", "Theta")),
        )
        assert removed.status_code == 204, removed.text
        assert [r.status_code for r in more] == [201, 201]
        keys = abbreviation_keys_by_term(stack, sql, acme.org)
        rows = sql(
            stack.contracts_db_url,
            "SELECT count(*) AS n FROM glossary_term WHERE organization_id = %s",
            acme.org,
        )
        assert int(rows[0]["n"]) == 6
        # Only the two terms with built-in short forms keep abbreviation rows.
        assert len(keys) == 2
        for term_keys in keys.values():
            assert len(term_keys) == len(set(term_keys))
            assert not {"rmt", "rmd"} & {word for key in term_keys for word in key.split()}
