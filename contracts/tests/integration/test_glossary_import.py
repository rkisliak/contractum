"""Bulk import of glossary terms: dry run, row errors, owners by name, all or nothing, one event.

A Data Steward (or Global admin) checks a CSV or JSON file against one folder and then imports
it. The dry run answers every row problem with a fixed text and the near-duplicates as warnings,
and writes nothing. A real import of a file with any problem is 422 ``import-invalid`` and writes
nothing; otherwise every row becomes a proposed term in one transaction, stamped with the import
id, and one ``glossary_import.completed`` event lists the terms. Owners are names resolved by
identity's found-only lookup. Callers without ``glossary:curate`` at the folder are refused.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import pytest
from dc_contracts.glossary.history import IMPORT_TERM_IDS_KEY
from dc_contracts.glossary.importer import (
    DUPLICATE_NAME,
    FIELD_PROBLEMS,
    IMPORT_COLUMNS,
    NAME_TAKEN,
    OWNER_UNKNOWN,
)
from dc_contracts.glossary.service import RELATED_TERM_REFUSED

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
MEANING_MARKER = "import-meaning-marker-3c1e"
# Planted in refused cells: no answer may ever repeat it.
PLANTED = "Zq7PlantedCell"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def csv_file(rows: list[dict[str, str]]) -> bytes:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(IMPORT_COLUMNS))
    writer.writeheader()
    for row in rows:
        writer.writerow({column: row.get(column, "") for column in IMPORT_COLUMNS})
    return out.getvalue().encode()


def csv_row(name: str, owner: str, **extra: str) -> dict[str, str]:
    row = {
        "name": name,
        "meaning": f"{MEANING_MARKER}: what {name} means.",
        "logical_type": "string",
        "classification": "internal",
        "pii": "no",
        "owner": owner,
    }
    row.update(extra)
    return row


def json_row(name: str, owner: str, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "name": name,
        "meaning": f"{MEANING_MARKER}: what {name} means.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": owner,
    }
    row.update(extra)
    return row


async def send(
    stack: Any,
    folder: str,
    token: str | None,
    body: bytes,
    *,
    media_type: str = "text/csv",
    dry_run: bool | None = None,
) -> httpx.Response:
    headers = {"Content-Type": media_type, **(bearer(token) if token else {})}
    params = {} if dry_run is None else {"dry_run": str(dry_run).lower()}
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}/folders/{folder}/imports", content=body, headers=headers, params=params
    )
    return response


def counts(stack: Any, sql: Sql) -> tuple[int, int, int]:
    terms = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM glossary_term")[0]["n"]
    versions = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM glossary_term_version")
    events = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]
    return int(terms), int(versions[0]["n"]), int(events)


def assert_problem(response: httpx.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"urn:dc:problem:{slug}"
    return body


async def approved_term(
    stack: Any, folder: str, proposer: str, proposer_id: str, approver: str, name: str
) -> dict[str, Any]:
    body = {
        "name": name,
        "meaning": f"What {name} means.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": proposer_id},
    }
    proposed = await stack.client.post(
        f"{GLOSSARY}/folders/{folder}/terms", json=body, headers=bearer(proposer)
    )
    assert proposed.status_code == 201, proposed.text
    version_id = proposed.json()["proposal"]["id"]
    decided = await stack.client.post(
        f"{GLOSSARY}/proposals/{version_id}/approve", headers=bearer(approver)
    )
    assert decided.status_code == 200, decided.text
    result: dict[str, Any] = decided.json()
    return result


async def test_a_steward_checks_a_file_then_imports_it_as_proposals_with_one_event(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other = await stack.chain()
        steward, steward_id = stack.token("steward")
        second, second_id = stack.token("second-steward")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(second_id, "data_steward", chain.org)
        payments = await stack.local_group(chain.org, "Payments Stewards")
        await stack.local_group(chain.org, "Shared Owners")
        await stack.local_group(other.org, "Shared Owners")
        customer = await approved_term(stack, chain.org, steward, steward_id, second, "Customer ID")

        valid = csv_file(
            [
                csv_row("Order Total", "Payments Stewards", related_terms="Customer ID"),
                csv_row(
                    "Basket Line",
                    "payments stewards",
                    synonyms="Cart Line | Basket Row",
                    pii="yes",
                    related_terms=customer["id"],
                ),
                csv_row("Customer IDs", "Payments Stewards", logical_type="integer"),
            ]
        )

        # The dry run (the default) checks every row and writes nothing.
        before = counts(stack, sql)
        checked = await send(stack, chain.org, steward, valid)
        assert checked.status_code == 200, checked.text
        answer = checked.json()
        assert {k: answer[k] for k in ("dry_run", "rows", "ready", "imported", "errors")} == {
            "dry_run": True,
            "rows": 3,
            "ready": 3,
            "imported": 0,
            "errors": [],
        }
        assert answer["import_id"] is None
        assert answer["term_ids"] == []
        assert {
            "row": 3,
            "similar_term_id": customer["id"],
            "similar_name": "Customer ID",
            "folder_id": chain.org,
        } in answer["warnings"]
        assert counts(stack, sql) == before

        # Every row problem, with fixed texts only; the real import of that file writes nothing.
        broken = json.dumps(
            [
                json_row("Ledger Code", f"{PLANTED}-nobody"),  # 1: unknown owner
                json_row("Account Name", "Shared Owners"),  # 2: ambiguous owner
                json_row("customer  id", "Payments Stewards"),  # 3: approved name in the chain
                json_row("Shipment", "Payments Stewards", related_terms=[f"{PLANTED} Term"]),
                json_row("Refund", "Payments Stewards", logical_type=PLANTED),  # 5
                json_row("Refund", "Payments Stewards"),  # 6: same name as row 5
                json_row("Invoice Line", "Payments Stewards"),  # 7: valid
            ]
        ).encode()
        checked = await send(stack, chain.org, steward, broken, media_type="application/json")
        assert checked.status_code == 200, checked.text
        answer = checked.json()
        expected_errors = [
            {"row": 1, "field": "owner", "problem": OWNER_UNKNOWN},
            {"row": 2, "field": "owner", "problem": OWNER_UNKNOWN},
            {"row": 3, "field": "name", "problem": NAME_TAKEN},
            {"row": 4, "field": "related_terms", "problem": RELATED_TERM_REFUSED},
            {"row": 5, "field": "name", "problem": DUPLICATE_NAME},
            {"row": 5, "field": "logical_type", "problem": FIELD_PROBLEMS["logical_type"]},
            {"row": 6, "field": "name", "problem": DUPLICATE_NAME},
        ]
        assert answer["errors"] == expected_errors
        assert (answer["rows"], answer["ready"]) == (7, 1)
        assert PLANTED not in checked.text
        refused = await send(
            stack, chain.org, steward, broken, media_type="application/json", dry_run=False
        )
        problem = assert_problem(refused, 422, "import-invalid")
        assert problem["row_errors"] == expected_errors
        assert PLANTED not in refused.text
        assert counts(stack, sql) == before

        # The real import: three proposals, one transaction, one event.
        imported = await send(stack, chain.org, steward, valid, dry_run=False)
        assert imported.status_code == 201, imported.text
        result = imported.json()
        assert (result["dry_run"], result["rows"], result["ready"], result["imported"]) == (
            False,
            3,
            3,
            3,
        )
        term_ids = result["term_ids"]
        assert len(term_ids) == 3
        assert result["errors"] == []
        terms, versions, events = counts(stack, sql)
        assert (terms, versions, events) == (before[0] + 3, before[1] + 3, before[2] + 1)

        rows = sql(
            stack.contracts_db_url,
            "SELECT t.id::text AS id, t.state, t.folder_id::text AS folder, v.state AS v_state, "
            "v.major, v.minor, v.import_id::text AS import_id, v.proposed_by, v.owner_type, "
            "v.owner_id, v.pii, v.synonyms, v.related_term_ids::text[] AS related "
            "FROM glossary_term t JOIN glossary_term_version v ON v.term_id = t.id "
            "WHERE t.id = ANY(%s::uuid[]) ORDER BY t.name",
            term_ids,
        )
        assert {row["id"] for row in rows} == set(term_ids)
        for row in rows:
            assert (row["state"], row["v_state"], row["major"], row["minor"]) == (
                "proposed",
                "proposed",
                1,
                0,
            )
            assert row["folder"] == chain.org
            assert row["import_id"] == result["import_id"]
            assert row["proposed_by"] == steward_id
            assert (row["owner_type"], row["owner_id"]) == ("local_group", payments)
        basket, customer_ids, order = rows  # ordered by name
        assert basket["pii"] is True
        assert basket["synonyms"] == ["Cart Line", "Basket Row"]
        assert basket["related"] == [customer["id"]] == order["related"]
        assert customer_ids["related"] == []

        event = sql(
            stack.contracts_db_url,
            "SELECT action, aggregate_type, aggregate_id, scope_path::text[] AS scope, before, "
            "after FROM outbox ORDER BY id DESC LIMIT 1",
        )[0]
        assert (event["action"], event["aggregate_type"], event["aggregate_id"]) == (
            "glossary_import.completed",
            "glossary_import",
            result["import_id"],
        )
        assert event["before"] is None
        assert event["scope"][-1] == chain.org
        after = event["after"]
        assert set(after) == {"folder_id", "count", IMPORT_TERM_IDS_KEY, "content_sha256"}
        assert (after["folder_id"], after["count"]) == (chain.org, 3)
        assert after[IMPORT_TERM_IDS_KEY] == term_ids
        assert re.fullmatch(r"[0-9a-f]{64}", after["content_sha256"])
        text = json.dumps(after)
        for leaked in (MEANING_MARKER, "Order Total", "Basket", "Cart Line"):
            assert leaked not in text

        # Each imported term's history shows the import; the terms go through normal approval.
        history = await stack.client.get(
            f"{GLOSSARY}/terms/{term_ids[0]}/history", headers=bearer(second)
        )
        assert history.status_code == 200, history.text
        assert [item["action"] for item in history.json()["items"]] == ["glossary_import.completed"]
        term = await stack.client.get(f"{GLOSSARY}/terms/{term_ids[0]}", headers=bearer(second))
        version_id = term.json()["proposal"]["id"]
        own = await stack.client.post(
            f"{GLOSSARY}/proposals/{version_id}/approve", headers=bearer(steward)
        )
        assert_problem(own, 403, "self-approval-refused")
        decided = await stack.client.post(
            f"{GLOSSARY}/proposals/{version_id}/approve", headers=bearer(second)
        )
        assert decided.status_code == 200, decided.text
        assert decided.json()["state"] == "approved"

        # The same file again: the approved term now takes its name, the others are proposals.
        again = await send(stack, chain.org, steward, valid)
        assert again.status_code == 200, again.text
        approved_name = decided.json()["name"]
        approved_row = [r["name"] for r in csv.DictReader(io.StringIO(valid.decode()))].index(
            approved_name
        ) + 1
        assert {"row": approved_row, "field": "name", "problem": NAME_TAKEN} in again.json()[
            "errors"
        ]


async def test_refused_callers_bodies_and_folders(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack(glossary_import_max_bytes=600, glossary_import_max_rows=2) as stack:
        chain = await stack.chain()
        other = await stack.chain()
        steward, steward_id = stack.token("steward")
        editor, editor_id = stack.token("editor")
        outsider, outsider_id = stack.token("outsider")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(outsider_id, "org_admin", other.org)
        await stack.local_group(chain.org, "Payments Stewards")
        body = csv_file([csv_row("Order Total", "Payments Stewards")])
        before = counts(stack, sql)

        # Who may import: glossary:curate at the folder (Data Stewards and the Global admin).
        assert (await send(stack, chain.team, None, body)).status_code == 401
        assert_problem(await send(stack, chain.team, editor, body), 403, "forbidden")
        assert_problem(await send(stack, chain.team, outsider, body), 404, "not-found")
        admin = await send(stack, chain.team, stack.admin_token, body)
        assert admin.status_code == 200, admin.text
        assert admin.json()["ready"] == 1

        # Media type, size, rows and unreadable files.
        plain = await send(stack, chain.org, steward, body, media_type="text/plain")
        assert_problem(plain, 415, "unsupported-media-type")
        large = csv_file([csv_row("Order Total", "Payments Stewards", meaning="x" * 700)])
        assert_problem(await send(stack, chain.org, steward, large), 413, "payload-too-large")
        rows = csv_file([csv_row(f"Term {i}", "Payments Stewards") for i in range(3)])
        too_many = assert_problem(
            await send(stack, chain.org, steward, rows), 413, "payload-too-large"
        )
        assert (
            too_many["detail"] == "The file holds more than 2 terms. Split it into smaller files."
        )
        unreadable = await send(
            stack, chain.org, steward, f"name,{PLANTED}\n".encode(), dry_run=False
        )
        assert_problem(unreadable, 422, "import-unreadable")
        assert PLANTED not in unreadable.text
        broken_json = await send(
            stack, chain.org, steward, b'{"name": 1}', media_type="application/json"
        )
        assert_problem(broken_json, 422, "import-unreadable")

        # Identity cannot answer the owner lookup: 503, never a guess.
        with stack.flaky_authz():
            outage = await send(stack, chain.org, steward, body)
        assert_problem(outage, 503, "service-unavailable")

        # An archived folder is read-only.
        archived = await stack.identity.post(
            f"/api/v1/identity/folders/{chain.project}/archive", headers=bearer(stack.admin_token)
        )
        assert archived.status_code == 200, archived.text
        assert_problem(
            await send(stack, chain.team, steward, body, dry_run=False), 409, "folder-archived"
        )
        assert counts(stack, sql) == before


async def test_the_import_event_lists_at_most_200_term_ids(make_stack: MakeStack, sql: Sql) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        steward, steward_id = stack.token("steward")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        await stack.local_group(chain.org, "Payments Stewards")
        body = json.dumps(
            [json_row(f"Bulk Term {i:03d}", "Payments Stewards") for i in range(201)]
        ).encode()
        imported = await send(
            stack, chain.org, steward, body, media_type="application/json", dry_run=False
        )
        assert imported.status_code == 201, imported.text
        result = imported.json()
        assert result["imported"] == 201
        assert len(result["term_ids"]) == 201
        event = sql(
            stack.contracts_db_url,
            "SELECT after FROM outbox WHERE aggregate_id = %s",
            result["import_id"],
        )
        assert len(event) == 1
        assert event[0]["after"]["count"] == 201
        assert event[0]["after"][IMPORT_TERM_IDS_KEY] == result["term_ids"][:200]
        stamped = sql(
            stack.contracts_db_url,
            "SELECT count(*) AS n FROM glossary_term_version WHERE import_id = %s::uuid",
            result["import_id"],
        )
        assert stamped[0]["n"] == 201
