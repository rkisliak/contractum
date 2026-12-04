"""Candidate sources: dry run, store, replace, dirty mark, one event, detection, authority.

A Data Steward checks a column inventory against a folder (dry run by default, nothing stored),
then stores it: one upload row, evidence rows with names and types only, the partition marked
dirty, one metadata-only ``glossary_candidate_source.uploaded`` event and the detector woken. A
newer upload replaces the older columns of the same (folder, table). Upload evidence is visible to
the folder's curators only. Callers without ``glossary:curate`` and archived folders are refused.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
GOLDEN = (
    Path(__file__).resolve().parents[3]
    / "clients/python/tests/fixtures/catalog/contractum-catalog-v1.json"
)
PLANTED = "Zq7PlantedUploadCell"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def upload(
    stack: Any,
    folder: str,
    token: str | None,
    body: bytes,
    *,
    media_type: str = "application/json",
    dry_run: bool | None = None,
) -> httpx.Response:
    headers = {"Content-Type": media_type, **(bearer(token) if token else {})}
    params = {} if dry_run is None else {"dry_run": str(dry_run).lower()}
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}/folders/{folder}/candidate-sources",
        content=body,
        headers=headers,
        params=params,
    )
    return response


def counts(stack: Any, sql: Sql) -> tuple[int, int, int]:
    def one(query: str) -> int:
        return int(sql(stack.contracts_db_url, query)[0]["n"])

    return (
        one("SELECT count(*) AS n FROM glossary_candidate_upload"),
        one("SELECT count(*) AS n FROM glossary_candidate_evidence"),
        one("SELECT count(*) AS n FROM outbox"),
    )


def assert_problem(response: httpx.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    assert body["type"] == f"urn:dc:problem:{slug}"
    return body


async def test_a_steward_checks_then_stores_a_catalog_file_and_replaces_its_tables(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        steward, steward_id = stack.token("steward")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        detector = stack.contracts_app.state.candidate_detector
        before = counts(stack, sql)

        checked = await upload(stack, chain.team, steward, GOLDEN.read_bytes())
        assert checked.status_code == 200, checked.text
        assert checked.json() == {
            "dry_run": True,
            "rows": 7,
            "ready": 7,
            "added": 0,
            "upload_id": None,
            "errors": [],
        }
        assert counts(stack, sql) == before

        stored = await upload(stack, chain.team, steward, GOLDEN.read_bytes(), dry_run=False)
        assert stored.status_code == 201, stored.text
        result = stored.json()
        assert result["added"] == 7
        assert result["upload_id"]
        assert detector._wake.is_set()  # the detector runs its next pass now
        rows = sql(
            stack.contracts_db_url,
            "SELECT * FROM glossary_candidate_evidence ORDER BY column_name",
        )
        assert len(rows) == 7
        email = next(row for row in rows if row["column_name"] == "email")
        assert email["source"] == "upload"
        assert str(email["folder_id"]) == chain.team
        assert str(email["partition_folder_id"]) == chain.org
        assert email["table_name"] == "glossary_export.customers"
        assert (email["key"], email["type_family"]) == ("email", "string")
        assert email["physical_type"] == "varchar(320)"
        # Only names and types are kept: no comment, no nullability, no type guess.
        assert email["description"] is None
        assert email["logical_type"] is None
        assert "Primary contact email" not in json.dumps([str(r) for r in rows])
        dirty = sql(
            stack.contracts_db_url,
            "SELECT dirty FROM glossary_detect_partition WHERE partition_folder_id = %s",
            chain.org,
        )
        assert dirty == [{"dirty": True}]

        [event] = sql(
            stack.contracts_db_url,
            "SELECT action, aggregate_type, aggregate_id, after FROM outbox "
            "WHERE aggregate_type = 'glossary_candidate_source'",
        )
        assert event["action"] == "glossary_candidate_source.uploaded"
        assert event["aggregate_id"] == result["upload_id"]
        assert set(event["after"]) == {
            "id",
            "folder_id",
            "partition_folder_id",
            "uploaded_by",
            "content_sha256",
            "rows",
            "added",
            "replaced",
            "tables",
        }
        assert event["after"]["rows"] == 7
        assert event["after"]["tables"] == 2
        assert "customer" not in json.dumps(event["after"])

        # A newer upload of one table replaces only that table's columns of this folder.
        newer = b"table,column,type\nglossary_export.customers,customer_id,bigint\n"
        replaced = await upload(
            stack, chain.team, steward, newer, media_type="text/csv", dry_run=False
        )
        assert replaced.status_code == 201, replaced.text
        left = sql(
            stack.contracts_db_url,
            "SELECT table_name, column_name FROM glossary_candidate_evidence "
            "ORDER BY table_name, column_name",
        )
        assert sorted((r["table_name"], r["column_name"]) for r in left) == [
            ("glossary_export.Order Lines", "line_no"),
            ("glossary_export.Order Lines", "sku"),
            ("glossary_export.customers", "customer_id"),
        ]
        [second] = sql(
            stack.contracts_db_url,
            "SELECT after FROM outbox WHERE aggregate_id = %s",
            replaced.json()["upload_id"],
        )
        assert second["after"]["replaced"] == 5


async def test_uploaded_columns_become_candidates_only_curators_see(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        steward, steward_id = stack.token("steward")
        reader, reader_id = stack.token("reader")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(reader_id, "team_reader", chain.team)
        body = json.dumps(
            [
                {"table": "crm.accounts", "column": "customer_email", "type": "varchar(320)"},
                {"table": "erp.orders", "column": "CustomerEmail", "type": "text"},
            ]
        ).encode()
        stored = await upload(stack, chain.team, steward, body, dry_run=False)
        assert stored.status_code == 201, stored.text
        await stack.contracts_app.state.candidate_detector.pass_once()

        page = await stack.client.get(f"{GLOSSARY}/candidates", headers=bearer(steward))
        [item] = page.json()["items"]
        assert item["sample_keys"] == ["customer email"]
        detail = await stack.client.get(
            f"{GLOSSARY}/candidates/{item['id']}", headers=bearer(steward)
        )
        assert {row["source"] for row in detail.json()["evidence"]} == {"upload"}
        assert detail.json()["can_act"] is True
        # A reader of the folder may not curate it, so upload evidence stays hidden.
        hidden = await stack.client.get(f"{GLOSSARY}/candidates", headers=bearer(reader))
        assert hidden.json() == {"items": [], "next_cursor": None}


async def test_row_errors_refused_callers_bodies_and_folders(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack(
        glossary_candidate_upload_max_bytes=400, glossary_candidate_upload_max_rows=2
    ) as stack:
        chain = await stack.chain()
        other = await stack.chain()
        steward, steward_id = stack.token("steward")
        editor, editor_id = stack.token("editor")
        outsider, outsider_id = stack.token("outsider")
        stack.grant_sql(steward_id, "data_steward", chain.org)
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(outsider_id, "org_admin", other.org)
        body = b"column,type\ncustomer_id,bigint\n"
        before = counts(stack, sql)

        # Who may upload: glossary:curate at the folder.
        assert (
            await upload(stack, chain.team, None, body, media_type="text/csv")
        ).status_code == 401
        assert_problem(
            await upload(stack, chain.team, editor, body, media_type="text/csv"), 403, "forbidden"
        )
        assert_problem(
            await upload(stack, chain.team, outsider, body, media_type="text/csv"),
            404,
            "not-found",
        )
        admin = await upload(stack, chain.team, stack.admin_token, body, media_type="text/csv")
        assert admin.status_code == 200, admin.text

        # Row errors: reported by the dry run without the cell, refused by the real upload.
        formula = f'column,type\n"=HYPERLINK({PLANTED})",text\n'.encode()
        checked = await upload(stack, chain.team, steward, formula, media_type="text/csv")
        assert checked.status_code == 200, checked.text
        assert checked.json()["ready"] == 0
        assert checked.json()["errors"][0]["field"] == "column"
        assert PLANTED not in checked.text
        refused = assert_problem(
            await upload(stack, chain.team, steward, formula, media_type="text/csv", dry_run=False),
            422,
            "import-invalid",
        )
        assert refused["row_errors"][0]["row"] == 1
        assert PLANTED not in json.dumps(refused)

        # Media type, bytes, rows and unreadable files.
        assert_problem(
            await upload(stack, chain.team, steward, body, media_type="text/plain"),
            415,
            "unsupported-media-type",
        )
        large = ("column,type\n" + "c,int\n" * 80).encode()
        assert_problem(
            await upload(stack, chain.team, steward, large, media_type="text/csv"),
            413,
            "payload-too-large",
        )
        rows = b"column,type\na,int\nb,int\nc,int\n"
        assert_problem(
            await upload(stack, chain.team, steward, rows, media_type="text/csv"),
            413,
            "payload-too-large",
        )
        assert_problem(
            await upload(
                stack, chain.team, steward, b"column,type\nid\xff,int\n", media_type="text/csv"
            ),
            422,
            "import-unreadable",
        )

        # An archived folder is read-only.
        archived = await stack.identity.post(
            f"/api/v1/identity/folders/{chain.project}/archive", headers=bearer(stack.admin_token)
        )
        assert archived.status_code == 200, archived.text
        assert_problem(
            await upload(stack, chain.team, steward, body, media_type="text/csv", dry_run=False),
            409,
            "folder-archived",
        )
        assert counts(stack, sql) == before
