"""Glossary edge paths that need the real database: empty files, punctuation queries, paging.

Each test drives one branch that the larger scenario files never reach: a file with no valid row,
a search with no letter or digit, an upload with no table column, a page after a cursor, and a
detector error that is not the document's fault.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest
from dc_auth.authorizer import FolderScope
from dc_contracts.glossary import detector as detector_module
from dc_contracts.glossary.detector import CandidateDetector
from dc_contracts.glossary.importer import FIELD_PROBLEMS, IMPORT_COLUMNS
from dc_contracts.glossary.usage import glossary_updates_page
from dc_contracts.glossary.visibility import TermScopes
from dc_contracts.settings import ContractsSettings

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def admin_owner(stack: Any) -> dict[str, str]:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    assert me.status_code == 200, me.text
    return {"type": "user", "id": str(me.json()["principal_id"])}


async def approved_term(stack: Any, folder: str, name: str) -> str:
    body = {
        "name": name,
        "meaning": "A business term used in the tests.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": await admin_owner(stack),
    }
    proposed = await stack.client.post(
        f"{GLOSSARY}/folders/{folder}/terms", json=body, headers=bearer(stack.admin_token)
    )
    assert proposed.status_code == 201, proposed.text
    decided = await stack.client.post(
        f"{GLOSSARY}/proposals/{proposed.json()['proposal']['id']}/approve",
        headers=bearer(stack.admin_token),
    )
    assert decided.status_code == 200, decided.text
    return str(proposed.json()["id"])


async def test_a_file_with_no_valid_row_is_checked_without_asking_identity_or_the_glossary(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        header = ",".join(IMPORT_COLUMNS)
        row = {column: "" for column in IMPORT_COLUMNS}
        row.update({"name": "Order Total", "logical_type": "bogus-type"})
        body = (header + "\n" + ",".join(row[column] for column in IMPORT_COLUMNS) + "\n").encode()

        checked = await stack.client.post(
            f"{GLOSSARY}/folders/{chain.team}/imports",
            content=body,
            headers={"Content-Type": "text/csv", **bearer(stack.admin_token)},
        )

        assert checked.status_code == 200, checked.text
        answer = checked.json()
        assert answer["ready"] == 0
        assert answer["rows"] == 1
        assert {e["field"] for e in answer["errors"]} >= {"logical_type"}
        assert FIELD_PROBLEMS["logical_type"] in {e["problem"] for e in answer["errors"]}
        assert sql(stack.contracts_db_url, "SELECT count(*) AS n FROM glossary_term")[0]["n"] == 0


async def test_a_query_with_no_letter_or_digit_finds_nothing(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        await approved_term(stack, chain.team, "Customer ID")

        found = await stack.client.get(
            f"{GLOSSARY}/terms", params={"q": "---"}, headers=bearer(stack.admin_token)
        )

        assert found.status_code == 200, found.text
        assert found.json()["items"] == []
        everything = await stack.client.get(f"{GLOSSARY}/terms", headers=bearer(stack.admin_token))
        assert [item["name"] for item in everything.json()["items"]] == ["Customer ID"]


async def test_an_upload_with_no_table_column_replaces_the_older_tableless_columns(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()

        async def upload(columns: str) -> Any:
            return await stack.client.post(
                f"{GLOSSARY}/folders/{chain.team}/candidate-sources",
                content=f"column,type\n{columns}".encode(),
                headers={"Content-Type": "text/csv", **bearer(stack.admin_token)},
                params={"dry_run": "false"},
            )

        first = await upload("customer_email,varchar\norder_total,decimal\n")
        assert first.status_code == 201, first.text
        second = await upload("customer_email,varchar\n")
        assert second.status_code == 201, second.text

        rows = sql(
            stack.contracts_db_url,
            "SELECT column_name, table_name, upload_id::text AS upload_id "
            "FROM glossary_candidate_evidence ORDER BY column_name",
        )
        assert [(r["column_name"], r["table_name"]) for r in rows] == [("customer_email", None)]
        assert rows[0]["upload_id"] == second.json()["upload_id"]


def bound_yaml(term: str) -> bytes:
    return (
        "apiVersion: v3.2.0\nkind: DataContract\n"
        f"id: urn:dc:gaps:{uuid.uuid4().hex}\n"
        'version: "1.0.0"\nstatus: active\nname: Orders\n'
        "schema:\n  - name: orders\n    properties:\n      - name: total\n"
        "        logicalType: string\n        authoritativeDefinitions:\n"
        "          - type: glossary\n"
        f"            url: https://dc.example/api/v1/glossary/terms/{term}/versions/1\n"
    ).encode()


async def test_the_updates_page_after_a_cursor_starts_after_it_and_an_empty_page_is_empty(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term = await approved_term(stack, chain.org, "Order Total")
        contracts = []
        for _ in range(2):
            contract, draft, etag = await stack.create_contract(chain.team, bound_yaml(term))
            published = await stack.publish(contract, draft, etag)
            assert published.status_code == 201, published.text
            contracts.append(uuid.UUID(str(contract)))
        proposed = await stack.client.post(
            f"{GLOSSARY}/terms/{term}/proposals",
            json={
                "name": "Order Total",
                "meaning": "A business term used in the tests.",
                "logical_type": "integer",
                "classification": "internal",
                "pii": False,
                "owner": await admin_owner(stack),
            },
            headers=bearer(stack.admin_token),
        )
        assert proposed.status_code == 201, proposed.text
        decided = await stack.client.post(
            f"{GLOSSARY}/proposals/{proposed.json()['proposal']['id']}/approve",
            json={"change_type": "breaking"},
            headers=bearer(stack.admin_token),
        )
        assert decided.status_code == 200, decided.text

        everyone = FolderScope(all=True)

        async def scopes() -> TermScopes:
            return TermScopes(read_approved=everyone, ancestors=frozenset(), read=everyone)

        async with stack.contracts_app.state.session_factory() as session:
            first = await glossary_updates_page(session, everyone, None, scopes, limit=1)
            assert [u.contract_id for u in first.items] == [min(contracts)]
            assert first.next_cursor is not None
            second = await glossary_updates_page(session, everyone, min(contracts), scopes)
            assert [u.contract_id for u in second.items] == [max(contracts)]
            past_all = await glossary_updates_page(
                session, everyone, uuid.UUID(int=2**128 - 1), scopes
            )
            assert past_all.items == []
            assert past_all.next_cursor is None


async def test_a_scan_error_that_is_not_the_documents_fault_fails_the_pass(
    make_stack: MakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Outage(Exception):
        pass

    async def broken(_self: Any, _session: Any, _row: Any) -> None:
        raise Outage

    async with make_stack() as stack:
        chain = await stack.chain()
        contract, draft, etag = await stack.create_contract(chain.team, bound_yaml("x"))
        assert (await stack.publish(contract, draft, etag)).status_code == 201
        det = CandidateDetector(
            stack.contracts_app.state.session_factory,
            ContractsSettings(database_url=stack.contracts_db_url),
        )
        monkeypatch.setattr(detector_module.CandidateDetector, "_replace_evidence", broken)

        with pytest.raises(Outage):
            await det.scan_once()
