"""Migration 0023 creates ``contract_term_binding`` and backfills published versions (D-R4).

The upgrade creates the table and its three indexes and indexes every non-draft version whose
document carries a glossary binding, with the version each binding resolves to at migration time
(``backfilled = true``). Drafts are not indexed. The downgrade drops the table. Back at head, the
models agree with the migrations (``alembic check``).
"""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from types import SimpleNamespace
from typing import Any

import pytest
from dc_contracts.migrate import SCRIPT_LOCATION, VERSION_TABLE
from dc_core.migrations import Command, run_alembic

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]
BEFORE = "0022_glossary_personal_indexes"
AFTER = "0023_term_bindings"
GLOSSARY = "/api/v1/glossary"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"


def _run(url: str, command: Command, revision: str = "head") -> None:
    run_alembic(
        script_location=SCRIPT_LOCATION,
        version_table=VERSION_TABLE,
        url=url,
        command=command,
        revision=revision,
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def post(stack: Any, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(stack.admin_token), json=body or {}
    )
    assert response.status_code in (200, 201), response.text
    answer: dict[str, Any] = response.json()
    return answer


async def approved_term(stack: Any, folder: str, name: str) -> str:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    body = {
        "name": name,
        "meaning": "A business term used in the tests.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": str(me.json()["principal_id"])},
    }
    term = await post(stack, f"/folders/{folder}/terms", body)
    await post(stack, f"/proposals/{term['proposal']['id']}/approve")
    return str(term["id"])


def bound_yaml(*terms: str) -> bytes:
    base = "https://dc.example/api/v1/glossary/terms"
    columns = "".join(
        f"      - name: col{index}\n        logicalType: string\n"
        "        authoritativeDefinitions:\n"
        f"          - type: glossary\n            url: {base}/{term}/versions/1\n"
        for index, term in enumerate(terms)
    )
    return (
        f"apiVersion: v3.2.0\nkind: DataContract\nid: urn:dc:mig:{uuid.uuid4().hex}\n"
        'version: "1.0.0"\nstatus: active\nname: Orders\nschema:\n  - name: orders\n'
        f"    properties:\n{columns}"
    ).encode()


def table_exists(stack: Any, sql: Sql) -> bool:
    rows = sql(stack.contracts_db_url, "SELECT to_regclass('contract_term_binding') AS t")
    return rows[0]["t"] is not None


async def test_upgrade_backfills_published_bindings_and_downgrade_drops_the_table(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        kept = await approved_term(stack, chain.org, "Order Total")
        retired = await approved_term(stack, chain.org, "Legacy Code")
        contract, version, etag = await stack.create_contract(
            chain.team, bound_yaml(kept, retired, UNKNOWN)
        )
        assert (await stack.publish(contract, version, etag)).status_code == 201
        _other, draft, _etag = await stack.create_contract(chain.team, bound_yaml(kept))
        await post(stack, f"/terms/{retired}/deprecate")

        _run(stack.contracts_db_url, "downgrade", BEFORE)
        assert not table_exists(stack, sql)

        _run(stack.contracts_db_url, "upgrade", AFTER)
        rows = sql(
            stack.contracts_db_url,
            "SELECT version_id::text AS version_id, term_id::text AS term_id, term_major,"
            " resolved_version, column_name, backfilled, created_by"
            " FROM contract_term_binding ORDER BY pointer",
        )
        assert rows == [
            {
                "version_id": version,
                "term_id": term,
                "term_major": 1,
                "resolved_version": resolved,
                "column_name": f"col{index}",
                "backfilled": True,
                "created_by": "system:contracts-migration-0023",
            }
            for index, (term, resolved) in enumerate(
                [(kept, "1.0"), (retired, "1.0"), (UNKNOWN, None)]
            )
        ]
        assert all(row["version_id"] != draft for row in rows)
        indexes = {
            row["indexname"]
            for row in sql(
                stack.contracts_db_url,
                "SELECT indexname FROM pg_indexes WHERE tablename = 'contract_term_binding'",
            )
        }
        assert {
            "ix_contract_term_binding_term",
            "ix_contract_term_binding_version_id",
            "ix_contract_term_binding_ancestor_ids",
        } <= indexes
        # Later migrations build on 0023: back at head, the models agree with the migrations.
        _run(stack.contracts_db_url, "upgrade", "head")
        _run(stack.contracts_db_url, "check", "head")


async def test_the_backfill_indexes_a_repeated_binding_once_and_skips_text_that_binds_nothing(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term = await approved_term(stack, chain.org, "Order Total")
        twice, twice_version, twice_etag = await stack.create_contract(
            chain.team, bound_yaml(term, term)
        )
        assert (await stack.publish(twice, twice_version, twice_etag)).status_code == 201
        mention = (
            bound_yaml()
            + b"      - name: col0\n        logicalType: string\n"
            + b"description:\n  purpose: see https://dc.example/api/v1/glossary/terms/x\n"
        )
        plain, plain_version, plain_etag = await stack.create_contract(chain.team, mention)
        assert (await stack.publish(plain, plain_version, plain_etag)).status_code == 201

        _run(stack.contracts_db_url, "downgrade", BEFORE)
        # A contract row whose ancestor list lacks its own folder is indexed with the folder added.
        sql(
            stack.contracts_db_url,
            "UPDATE contract SET ancestor_ids = array_remove(ancestor_ids, folder_id)"
            " WHERE id = %s",
            twice,
        )
        _run(stack.contracts_db_url, "upgrade", AFTER)

        rows = sql(
            stack.contracts_db_url,
            "SELECT version_id::text AS version_id, resolved_version, column_name"
            " FROM contract_term_binding ORDER BY pointer",
        )
        assert rows == [
            {"version_id": twice_version, "resolved_version": "1.0", "column_name": "col0"},
            {"version_id": twice_version, "resolved_version": "1.0", "column_name": "col1"},
        ]


@pytest.mark.parametrize(
    ("state", "current_major", "major", "expected"),
    [
        ("approved", 1, 1, "1.3"),
        ("approved", 1, 2, None),  # a major above the term's current one is not released
        ("approved", None, 1, None),
        ("deprecated", 1, 1, "1.3"),
        ("deprecated", None, 2, "2.3"),  # a retired term keeps resolving every released major
        ("proposed", 1, 1, None),
    ],
)
def test_a_binding_resolves_only_to_a_released_version_of_a_live_or_retired_term(
    state: str, current_major: int | None, major: int, expected: str | None
) -> None:
    migration = importlib.import_module("dc_contracts.migrations.versions.0023_term_bindings")
    row = SimpleNamespace(term_state=state, current_major=current_major, minor=3)
    assert migration._resolved_version(row, major) == expected
    assert migration._resolved_version(None, major) is None
    assert migration._resolved_version(SimpleNamespace(minor=None), major) is None
