"""Migration 0024 makes ``glossary.term.breaking_approved`` a known notice type (IMPC-03).

The upgrade widens ``ck_card_notice_event_type_known``; the downgrade deletes the notices of the
new type with their deliveries, then restores the previous constraint. The models agree with the
migrations afterwards (``alembic check``).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import psycopg
import pytest
from dc_contracts.migrate import SCRIPT_LOCATION, VERSION_TABLE
from dc_core.migrations import run_alembic

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]
BEFORE = "0023_term_bindings"
AFTER = "0024_term_notice_type"
TERM_NOTICE = "glossary.term.breaking_approved"
BREAKING = "contract.version.breaking_published"


def _run(url: str, command: str, revision: str = "head") -> None:
    run_alembic(
        script_location=SCRIPT_LOCATION,
        version_table=VERSION_TABLE,
        url=url,
        command=command,  # type: ignore[arg-type]
        revision=revision,
    )


def _check_text(url: str, sql: Sql) -> str:
    rows = sql(
        url,
        "SELECT pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conname = 'ck_card_notice_event_type_known'",
    )
    return " ".join(r["def"] for r in rows)


def test_the_upgrade_widens_the_check_and_the_downgrade_restores_it(
    fresh_db_url: str, sql: Sql
) -> None:
    _run(fresh_db_url, "upgrade", BEFORE)
    assert TERM_NOTICE not in _check_text(fresh_db_url, sql)

    _run(fresh_db_url, "upgrade", AFTER)
    assert TERM_NOTICE in _check_text(fresh_db_url, sql)
    assert BREAKING in _check_text(fresh_db_url, sql)

    _run(fresh_db_url, "downgrade", BEFORE)
    assert TERM_NOTICE not in _check_text(fresh_db_url, sql)
    assert BREAKING in _check_text(fresh_db_url, sql)

    _run(fresh_db_url, "upgrade", "head")
    _run(fresh_db_url, "check", "head")


async def test_the_downgrade_deletes_the_notices_of_the_new_type_first(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        contract, _ = await stack.publish_versions(chain.team, ["1.0.0"])
        card = await stack.create_card(chain.team, email_enabled=True)
        url = stack.contracts_db_url
        for event_type in (TERM_NOTICE, "contract.version.published"):
            notice = sql(
                url,
                "INSERT INTO card_notice (card_id, event_type, contract_id, payload, dedupe_key,"
                " occurred_at) VALUES (%s, %s, %s, '{}'::jsonb, %s, now()) RETURNING id",
                card["id"],
                event_type,
                contract,
                f"test:{event_type}",
            )[0]["id"]
            sql(
                url,
                "INSERT INTO card_notice_delivery (notice_id, channel) VALUES (%s, 'email')",
                notice,
            )

        _run(url, "downgrade", BEFORE)
        rows = sql(url, "SELECT event_type FROM card_notice ORDER BY event_type")
        assert [row["event_type"] for row in rows] == ["contract.version.published"]
        assert sql(url, "SELECT count(*) AS n FROM card_notice_delivery")[0]["n"] == 1
        with pytest.raises(psycopg.errors.CheckViolation):
            sql(
                url,
                "INSERT INTO card_notice (card_id, event_type, contract_id, payload, dedupe_key,"
                " occurred_at) VALUES (%s, %s, %s, '{}'::jsonb, 'again', now())",
                card["id"],
                TERM_NOTICE,
                contract,
            )
        _run(url, "upgrade", "head")
