"""Migration 0022 adds the indexes of the personal glossary lists.

``ix_glossary_term_overdue (review_by, id) WHERE state = 'approved'`` serves the overdue list and
``ix_glossary_term_version_proposed_by (proposed_by, id)`` a proposer's own proposals and notices.
The upgrade creates both, the downgrade drops both, the models agree with the migrations
afterwards (``alembic check``), and both list shapes can be answered from the indexes.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from dc_contracts.migrate import SCRIPT_LOCATION, VERSION_TABLE
from dc_core.migrations import run_alembic

pytestmark = pytest.mark.integration

Sql = Callable[..., list[dict[str, Any]]]
BEFORE = "0021_glossary_history_index"
AFTER = "0022_glossary_personal_indexes"
OVERDUE_INDEX = "ix_glossary_term_overdue"
PROPOSED_BY_INDEX = "ix_glossary_term_version_proposed_by"


def _run(url: str, command: str, revision: str = "head") -> None:
    run_alembic(
        script_location=SCRIPT_LOCATION,
        version_table=VERSION_TABLE,
        url=url,
        command=command,  # type: ignore[arg-type]
        revision=revision,
    )


def _definitions(url: str, sql: Sql) -> dict[str, str]:
    rows = sql(
        url,
        "SELECT indexname, indexdef FROM pg_indexes WHERE indexname IN (%s, %s)",
        OVERDUE_INDEX,
        PROPOSED_BY_INDEX,
    )
    return {str(row["indexname"]): str(row["indexdef"]) for row in rows}


def test_the_upgrade_adds_both_indexes_and_the_downgrade_drops_them(
    fresh_db_url: str, sql: Sql
) -> None:
    _run(fresh_db_url, "upgrade", BEFORE)
    assert _definitions(fresh_db_url, sql) == {}

    _run(fresh_db_url, "upgrade", AFTER)
    definitions = _definitions(fresh_db_url, sql)
    assert "ON public.glossary_term " in definitions[OVERDUE_INDEX]
    assert "(review_by, id)" in definitions[OVERDUE_INDEX]
    assert "WHERE (state = 'approved'::text)" in definitions[OVERDUE_INDEX]
    assert "ON public.glossary_term_version " in definitions[PROPOSED_BY_INDEX]
    assert "(proposed_by, id)" in definitions[PROPOSED_BY_INDEX]

    _run(fresh_db_url, "downgrade", BEFORE)
    assert _definitions(fresh_db_url, sql) == {}

    _run(fresh_db_url, "upgrade", "head")
    assert set(_definitions(fresh_db_url, sql)) == {OVERDUE_INDEX, PROPOSED_BY_INDEX}
    _run(fresh_db_url, "check", "head")


def test_the_list_shapes_can_be_answered_from_the_indexes(fresh_db_url: str) -> None:
    _run(fresh_db_url, "upgrade", "head")
    shapes = {
        OVERDUE_INDEX: "SELECT id FROM glossary_term WHERE state = 'approved' "
        "AND review_by < DATE '2030-01-01' ORDER BY review_by, id LIMIT 51",
        PROPOSED_BY_INDEX: "SELECT id FROM glossary_term_version WHERE proposed_by = 'local:x' "
        "ORDER BY id DESC LIMIT 51",
    }
    url = fresh_db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url) as conn:
        # With sequential scans priced out, the planner must find an index of the right shape.
        conn.execute("SET enable_seqscan = off")
        for index, query in shapes.items():
            plan = "\n".join(str(row[0]) for row in conn.execute(f"EXPLAIN {query}").fetchall())
            assert index in plan, plan
            assert "Sort" not in plan, plan
