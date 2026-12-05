"""Editor hints: ``POST /api/v1/glossary/term-matches`` against the real database.

A column matches a term when its normalised name equals one of the term's stored keys (name,
synonym or abbreviation spelling), exactly. Only approved or proposed terms the caller may read
match, and only in the contract's folder or a folder above it: never a sibling, a folder below,
another Organization or a hidden folder. An unknown or unreadable folder is the same 404.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import psycopg
import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]

GLOSSARY = "/api/v1/glossary"
MATCHES = f"{GLOSSARY}/term-matches"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": "A business term used in the tests.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }
    body.update(overrides)
    return body


async def admin_id(stack: Any) -> str:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    return str(me.json()["principal_id"])


async def propose(stack: Any, folder: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
    response = await stack.client.post(
        f"{GLOSSARY}/folders/{folder}/terms", headers=bearer(token), json=body
    )
    assert response.status_code == 201, response.text
    term: dict[str, Any] = response.json()
    return term


async def approve(stack: Any, version_id: str, approver: str) -> None:
    response = await stack.client.post(
        f"{GLOSSARY}/proposals/{version_id}/approve", headers=bearer(approver)
    )
    assert response.status_code == 200, response.text


async def approved(
    stack: Any, folder: str, proposer: str, approver: str, body: dict[str, Any]
) -> str:
    term = await propose(stack, folder, proposer, body)
    await approve(stack, term["proposal"]["id"], approver)
    term_id: str = term["id"]
    return term_id


async def matches_call(stack: Any, token: str | None, body: Any) -> httpx.Response:
    headers = bearer(token) if token is not None else {}
    response: httpx.Response = await stack.client.post(MATCHES, headers=headers, json=body)
    return response


async def matches(
    stack: Any, token: str, folder_id: str, columns: list[str], **extra: Any
) -> dict[str, Any]:
    response = await matches_call(
        stack, token, {"folder_id": folder_id, "columns": columns, **extra}
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def matched_terms(
    stack: Any, token: str, folder_id: str, columns: list[str]
) -> dict[str, Any]:
    """Column name to the ids of its matched terms."""
    body = await matches(stack, token, folder_id, columns)
    return {row["column"]: [term["id"] for term in row["terms"]] for row in body["columns"]}


def block(stack: Any, folder_id: str) -> None:
    url = stack.identity_db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("UPDATE folder SET block_inheritance = true WHERE id = %s", (folder_id,))


async def test_columns_match_visible_terms_of_the_folder_and_above_only(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        elsewhere = await stack.chain()
        sibling_team = await stack.folder(chain.project, "sibling")
        hidden_team = await stack.folder(chain.project, "hidden")
        admin, owner = stack.admin_token, await admin_id(stack)
        author, author_id = stack.token("author")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("team-reader")
        org_reader, org_reader_id = stack.token("org-reader")
        for org in (chain.org, elsewhere.org):
            stack.grant_sql(author_id, "org_admin", org)
            stack.grant_sql(steward_id, "data_steward", org)
            stack.grant_sql(org_reader_id, "org_reader", org)
        stack.grant_sql(reader_id, "team_reader", chain.team)

        root_term = await approved(
            stack, stack.root_id, admin, admin, term_body("Customer ID", owner, synonyms=["Client"])
        )
        org_term = await approved(
            stack, chain.org, author, steward, term_body("Order Total", author_id)
        )
        team_term = await approved(
            stack, chain.team, author, steward, term_body("Child Code", author_id)
        )
        sibling = await approved(
            stack, sibling_team, author, steward, term_body("Sibling Code", author_id)
        )
        other = await approved(
            stack, elsewhere.org, author, steward, term_body("Other Code", author_id)
        )
        secret = await approved(
            stack, hidden_team, author, steward, term_body("Secret Code", author_id)
        )
        block(stack, hidden_team)
        columns = [
            "customer_id",
            "CLIENTS",
            "order_total",
            "child_code",
            "sibling_code",
            "other_code",
            "secret_code",
            "no_such_term",
        ]

        # The team folder and every folder above it: ROOT, the Organization and the team itself.
        body = await matches(stack, reader, chain.team, columns)
        assert set(body) == {"columns", "bindings"}  # no count, no total
        assert {row["column"]: [t["id"] for t in row["terms"]] for row in body["columns"]} == {
            "customer_id": [root_term],
            "CLIENTS": [root_term],
            "order_total": [org_term],
            "child_code": [team_term],
        }
        first = body["columns"][0]
        assert first["more"] is False
        assert first["terms"][0] == {
            "id": root_term,
            "name": "Customer ID",
            "state": "approved",
            "major": 1,
            "matched_on": "name",
            "meaning_preview": "A business term used in the tests.",
            "logical_type": "string",
            "classification": "internal",
        }
        assert body["columns"][1]["terms"][0]["matched_on"] == "synonym"

        # A term below the folder is outside the chain, though the reader sees it.
        assert team_term not in str(await matched_terms(stack, org_reader, chain.project, columns))
        assert (await matched_terms(stack, org_reader, chain.team, ["child_code"])) == {
            "child_code": [team_term]
        }
        # A sibling's or another Organization's term never matches here, but does in its own chain.
        assert (await matched_terms(stack, org_reader, sibling_team, ["sibling_code"])) == {
            "sibling_code": [sibling]
        }
        assert (await matched_terms(stack, org_reader, elsewhere.team, ["other_code"])) == {
            "other_code": [other]
        }
        # A hidden folder is unreadable even for the Organization reader: the 404.
        hidden = await matches_call(
            stack, org_reader, {"folder_id": hidden_team, "columns": ["secret_code"]}
        )
        assert hidden.status_code == 404, hidden.text
        assert secret not in str(await matched_terms(stack, org_reader, chain.project, columns))


async def test_proposals_match_for_proposal_readers_and_abbreviations_use_the_org_list(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        admin = stack.admin_token
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)

        proposed = (
            await propose(stack, chain.team, editor, term_body("Invoice Number", editor_id))
        )["id"]
        # The editor reads proposals in the team folder; a read-approved reader does not.
        editor_view = await matches(stack, editor, chain.team, ["invoice_number"])
        assert [t["id"] for t in editor_view["columns"][0]["terms"]] == [proposed]
        assert editor_view["columns"][0]["terms"][0]["state"] == "proposed"
        hidden = await matches(stack, reader, chain.team, ["invoice_number"])
        assert hidden == {"columns": [], "bindings": []}

        # The Organization's own short form spells the term's keys, so "rmt_date" matches.
        added = await stack.client.post(
            f"{GLOSSARY}/organizations/{chain.org}/abbreviations",
            headers=bearer(admin),
            json={"abbr": "rmt", "expansion": "remittance"},
        )
        assert added.status_code == 201, added.text
        remittance = await approved(
            stack, chain.team, editor, steward, term_body("Remittance Date", editor_id)
        )
        found = await matches(stack, reader, chain.team, ["rmt_date", "remittance_dates"])
        by_column = {row["column"]: row["terms"] for row in found["columns"]}
        assert [t["id"] for t in by_column["rmt_date"]] == [remittance]
        assert by_column["rmt_date"][0]["matched_on"] == "abbreviation"
        assert by_column["remittance_dates"][0]["matched_on"] == "name"


async def test_folders_callers_and_bodies_are_checked(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        elsewhere = await stack.chain()
        editor, editor_id = stack.token("editor")
        stack.grant_sql(editor_id, "team_editor", chain.team)

        # An unknown folder and a folder the caller cannot read answer the same 404.
        unknown = await matches_call(stack, editor, {"folder_id": UNKNOWN, "columns": ["a"]})
        unreadable = await matches_call(
            stack, editor, {"folder_id": elsewhere.team, "columns": ["a"]}
        )
        for response in (unknown, unreadable):
            assert response.status_code == 404, response.text
            assert response.headers["content-type"] == "application/problem+json"
        strip = ("instance", "request_id")
        assert {k: v for k, v in unknown.json().items() if k not in strip} == {
            k: v for k, v in unreadable.json().items() if k not in strip
        }

        # Caps are explicit: more is a 422, never a silent cut.
        for body in (
            {"folder_id": chain.team, "columns": ["c"] * 1001},
            {"folder_id": chain.team, "columns": ["c" * 513]},
            {"folder_id": chain.team, "columns": ["a\x00b"]},
            {"folder_id": chain.team, "columns": ["a"], "extra": 1},
            {"columns": ["a"]},
        ):
            response = await matches_call(stack, editor, body)
            assert response.status_code == 422, response.text
            assert response.json()["type"] == "urn:dc:problem:validation-error"
        assert (
            await matches_call(stack, editor, {"folder_id": chain.team, "columns": ["c"] * 1000})
        ).status_code == 200

        # Anonymous callers are 401.
        anonymous = await matches_call(stack, None, {"folder_id": chain.team, "columns": ["a"]})
        assert anonymous.status_code == 401


def spec_of(body: dict[str, Any], term_id: str, major: int) -> dict[str, Any]:
    [spec] = [s for s in body["bindings"] if (s["term_id"], s["major"]) == (term_id, major)]
    return spec


NOT_AVAILABLE_FIELDS = (
    "state",
    "version",
    "name",
    "meaning",
    "logical_type",
    "format",
    "classification",
    "allowed_values",
    "unit",
)


async def test_bindings_resolve_the_pinned_spec_without_an_existence_oracle(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling_team = await stack.folder(chain.project, "sibling")
        hidden_team = await stack.folder(chain.project, "hidden")
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(editor_id, "org_admin", chain.org)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        stack.grant_sql(reader_id, "team_reader", sibling_team)

        # Versions 1.0, 1.1 and 2.0 of one term: major 1 pins 1.1.
        base = term_body(
            "Payment Status",
            editor_id,
            format="code",
            allowed_values=["open", "paid"],
            unit="status",
        )
        term_id = await approved(stack, chain.org, editor, steward, base)
        changes = ({"meaning": "The status of one payment."}, {"classification": "confidential"})
        for change in changes:
            proposed = await stack.client.post(
                f"{GLOSSARY}/terms/{term_id}/proposals",
                headers=bearer(editor),
                json={**base, **change},
            )
            assert proposed.status_code == 201, proposed.text
            await approve(stack, proposed.json()["proposal"]["id"], steward)
        never = (await propose(stack, chain.team, editor, term_body("Draft Code", editor_id)))["id"]
        sibling = await approved(
            stack, sibling_team, editor, steward, term_body("Sibling Code", editor_id)
        )
        secret = await approved(
            stack, hidden_team, editor, steward, term_body("Secret Code", editor_id)
        )
        block(stack, hidden_team)
        deprecated = await approved(
            stack, chain.org, editor, steward, term_body("Old Code", editor_id)
        )
        gone = await stack.client.post(
            f"{GLOSSARY}/terms/{deprecated}/deprecate", headers=bearer(steward)
        )
        assert gone.status_code == 200, gone.text

        bindings = [
            {"term_id": term_id, "major": 1},
            {"term_id": term_id, "major": 1},
            {"term_id": term_id, "major": 2},
            {"term_id": term_id, "major": 3},
            {"term_id": deprecated, "major": 1},
            {"term_id": never, "major": 1},
            {"term_id": sibling, "major": 1},
            {"term_id": secret, "major": 1},
            {"term_id": UNKNOWN, "major": 1},
        ]
        body = await matches(stack, reader, chain.team, [], bindings=bindings)
        # Duplicates are answered once, in the order sent.
        assert [(s["term_id"], s["major"]) for s in body["bindings"]] == [
            (term_id, 1),
            (term_id, 2),
            (term_id, 3),
            (deprecated, 1),
            (never, 1),
            (sibling, 1),
            (secret, 1),
            (UNKNOWN, 1),
        ]
        assert spec_of(body, term_id, 1) == {
            "term_id": term_id,
            "major": 1,
            "status": "resolved",
            "state": "approved",
            "version": "1.1",
            "name": "Payment Status",
            "meaning": "The status of one payment.",
            "logical_type": "string",
            "format": "code",
            "classification": "internal",
            "allowed_values": ["open", "paid"],
            "unit": "status",
        }
        two = spec_of(body, term_id, 2)
        assert (two["version"], two["classification"]) == ("2.0", "confidential")
        old = spec_of(body, deprecated, 1)
        assert (old["status"], old["state"], old["version"]) == ("resolved", "deprecated", "1.0")
        outside = spec_of(body, sibling, 1)
        assert outside["status"] == "outside_chain"
        assert outside["name"] == "Sibling Code"
        assert all(outside[field] is None for field in NOT_AVAILABLE_FIELDS if field != "name")
        # A never-approved major, a proposal the reader may not read, a hidden term and an unknown
        # id answer exactly alike.
        blank = [
            {k: v for k, v in spec_of(body, t, m).items() if k not in ("term_id", "major")}
            for t, m in ((term_id, 3), (never, 1), (secret, 1), (UNKNOWN, 1))
        ]
        assert blank == [{"status": "not_available", **dict.fromkeys(NOT_AVAILABLE_FIELDS)}] * 4

        # The proposer reads proposals in the team folder: the proposal resolves for them.
        mine = await matches(
            stack, editor, chain.team, [], bindings=[{"term_id": never, "major": 1}]
        )
        [proposal] = mine["bindings"]
        assert (proposal["status"], proposal["state"], proposal["version"]) == (
            "resolved",
            "proposed",
            "1.0",
        )

        # Caps: more than 1000 bindings, major 0 and a major over 999999 are 422.
        for bad in (
            [{"term_id": term_id, "major": 1}] * 1001,
            [{"term_id": term_id, "major": 0}],
            [{"term_id": term_id, "major": 1000000}],
        ):
            response = await matches_call(
                stack, reader, {"folder_id": chain.team, "columns": [], "bindings": bad}
            )
            assert response.status_code == 422, response.text
