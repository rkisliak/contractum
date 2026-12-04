"""Migration 0026 adds the glossary candidate tables and drops them again.

The upgrade creates the six tables of the candidate detector, the downgrade removes them, and the
models agree with the migrations afterwards (``alembic check``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from dc_contracts.migrate import SCRIPT_LOCATION, VERSION_TABLE
from dc_core.migrations import Command, run_alembic

pytestmark = pytest.mark.integration

Sql = Callable[..., list[dict[str, Any]]]
BEFORE = "0025_term_key_approved_since"
AFTER = "0026_glossary_candidates"
TABLES = {
    "glossary_candidate",
    "glossary_candidate_key",
    "glossary_candidate_evidence",
    "glossary_candidate_upload",
    "glossary_detect_scan",
    "glossary_detect_partition",
}


def _run(url: str, command: Command, revision: str = "head") -> None:
    run_alembic(
        script_location=SCRIPT_LOCATION,
        version_table=VERSION_TABLE,
        url=url,
        command=command,
        revision=revision,
    )


def _tables(url: str, sql: Sql) -> set[str]:
    rows = sql(
        url,
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        " AND (tablename LIKE 'glossary_candidate%%' OR tablename LIKE 'glossary_detect%%')",
    )
    return {str(row["tablename"]) for row in rows}


def test_the_upgrade_adds_the_tables_and_the_downgrade_drops_them(
    fresh_db_url: str, sql: Sql
) -> None:
    _run(fresh_db_url, "upgrade", BEFORE)
    assert _tables(fresh_db_url, sql) == set()

    _run(fresh_db_url, "upgrade", AFTER)
    assert _tables(fresh_db_url, sql) == TABLES
    gin = sql(
        fresh_db_url,
        "SELECT indexdef FROM pg_indexes WHERE indexname = %s",
        "ix_glossary_candidate_evidence_folder_ancestor_ids",
    )
    assert "USING gin (folder_ancestor_ids)" in str(gin[0]["indexdef"])

    _run(fresh_db_url, "downgrade", BEFORE)
    assert _tables(fresh_db_url, sql) == set()

    _run(fresh_db_url, "upgrade", "head")
    assert _tables(fresh_db_url, sql) == TABLES
    _run(fresh_db_url, "check", "head")


def test_evidence_rows_must_name_their_source(fresh_db_url: str, sql: Sql) -> None:
    _run(fresh_db_url, "upgrade", "head")
    with pytest.raises(Exception, match="ck_glossary_candidate_evidence_source_ids"):
        sql(
            fresh_db_url,
            "INSERT INTO glossary_candidate_evidence (partition_folder_id, key, type_family,"
            " source, folder_id, folder_ancestor_ids, column_name) VALUES (uuidv7(), 'k', 'string',"
            " 'contract', uuidv7(), '{}', 'k')",
        )
