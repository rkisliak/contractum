"""Migration 0025 adds ``glossary_term_key.approved_since`` and backfills it (MAND-03).

The upgrade stamps the name and synonym keys of approved terms and leaves proposal heads and
abbreviation rows null; the downgrade drops the column. The models agree with the migrations
afterwards (``alembic check``).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest
from dc_contracts.migrate import SCRIPT_LOCATION, VERSION_TABLE
from dc_core.migrations import run_alembic

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]
BEFORE = "0024_term_notice_type"
AFTER = "0025_term_key_approved_since"


def _run(url: str, command: str, revision: str = "head") -> None:
    run_alembic(
        script_location=SCRIPT_LOCATION,
        version_table=VERSION_TABLE,
        url=url,
        command=command,  # type: ignore[arg-type]
        revision=revision,
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _propose(stack: Any, folder: str, name: str, owner: str) -> dict[str, Any]:
    response = await stack.client.post(
        f"/api/v1/glossary/folders/{folder}/terms",
        headers=bearer(stack.admin_token),
        json={
            "name": name,
            "synonyms": [f"{name} Alias"],
            "meaning": "A business term used in the tests.",
            "logical_type": "string",
            "classification": "internal",
            "pii": False,
            "owner": {"type": "user", "id": owner},
        },
    )
    assert response.status_code == 201, response.text
    answer: dict[str, Any] = response.json()
    return answer


def _column(url: str, sql: Sql) -> list[dict[str, Any]]:
    return sql(
        url,
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_name = 'glossary_term_key' AND column_name = 'approved_since'",
    )


async def test_the_upgrade_backfills_approved_name_and_synonym_keys(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
        owner = str(me.json()["principal_id"])
        approved = await _propose(stack, chain.org, "Customer Code", owner)
        response = await stack.client.post(
            f"/api/v1/glossary/proposals/{approved['proposal']['id']}/approve",
            headers=bearer(stack.admin_token),
        )
        assert response.status_code == 200, response.text
        pending = await _propose(stack, chain.org, "Pending Code", owner)
        url = stack.contracts_db_url

        _run(url, "downgrade", BEFORE)
        assert _column(url, sql) == []
        _run(url, "upgrade", AFTER)
        assert len(_column(url, sql)) == 1

        rows = sql(
            url,
            "SELECT term_id::text AS term_id, kind, approved_since IS NOT NULL AS stamped"
            " FROM glossary_term_key",
        )
        approved_rows = [r for r in rows if r["term_id"] == approved["id"]]
        pending_rows = [r for r in rows if r["term_id"] == pending["id"]]
        assert {r["kind"] for r in approved_rows} >= {"name", "synonym", "abbreviation"}
        for row in approved_rows:
            assert row["stamped"] is (row["kind"] in ("name", "synonym"))
        assert pending_rows
        assert not any(row["stamped"] for row in pending_rows)

        _run(url, "upgrade", "head")
        _run(url, "check", "head")
