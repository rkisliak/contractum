"""Migration 0021 adds the two partial outbox indexes a glossary term's history reads.

``ix_outbox_glossary_term_history (aggregate_id, id)`` covers the term's own events and the GIN
index ``ix_outbox_glossary_import_term_ids`` the imports that list the term. The upgrade creates
both, the downgrade drops both, the models agree with the migrations afterwards (``alembic
check``), and the history statement uses them instead of scanning the outbox, also on a generic
plan.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from dc_contracts.glossary.history import history_statement
from dc_contracts.migrate import SCRIPT_LOCATION, VERSION_TABLE
from dc_core.migrations import run_alembic
from sqlalchemy.dialects import postgresql

pytestmark = pytest.mark.integration

Sql = Callable[..., list[dict[str, Any]]]
BEFORE = "0020_glossary"
AFTER = "0021_glossary_history_index"
TERM_INDEX = "ix_outbox_glossary_term_history"
IMPORT_INDEX = "ix_outbox_glossary_import_term_ids"
TERM_ID = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"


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
        "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'outbox' "
        "AND indexname IN (%s, %s)",
        TERM_INDEX,
        IMPORT_INDEX,
    )
    return {str(row["indexname"]): str(row["indexdef"]) for row in rows}


def test_the_upgrade_adds_both_history_indexes_and_the_downgrade_drops_them(
    fresh_db_url: str, sql: Sql
) -> None:
    _run(fresh_db_url, "upgrade", BEFORE)
    assert _definitions(fresh_db_url, sql) == {}

    _run(fresh_db_url, "upgrade", AFTER)
    definitions = _definitions(fresh_db_url, sql)
    assert "(aggregate_id, id)" in definitions[TERM_INDEX]
    assert "WHERE (aggregate_type = 'glossary_term'::text)" in definitions[TERM_INDEX]
    assert "USING gin" in definitions[IMPORT_INDEX]
    assert "(after -> 'term_ids'::text)" in definitions[IMPORT_INDEX]
    assert "WHERE (aggregate_type = 'glossary_import'::text)" in definitions[IMPORT_INDEX]

    _run(fresh_db_url, "downgrade", BEFORE)
    assert _definitions(fresh_db_url, sql) == {}

    _run(fresh_db_url, "upgrade", "head")
    assert set(_definitions(fresh_db_url, sql)) == {TERM_INDEX, IMPORT_INDEX}
    _run(fresh_db_url, "check", "head")


def test_the_history_statement_reads_the_indexes_not_the_whole_outbox(
    fresh_db_url: str, sql: Sql
) -> None:
    _run(fresh_db_url, "upgrade", "head")
    url = fresh_db_url
    # Many unrelated events, a few of the term, and imports with and without it.
    sql(
        url,
        "INSERT INTO outbox (event_id, aggregate_type, aggregate_id, action, actor, after) "
        "SELECT gen_random_uuid(), 'contract', gen_random_uuid()::text, 'contract.created', "
        "'{}'::jsonb, '{}'::jsonb FROM generate_series(1, 5000)",
    )
    sql(
        url,
        "INSERT INTO outbox (event_id, aggregate_type, aggregate_id, action, actor, after) "
        "SELECT gen_random_uuid(), 'glossary_term', %s, 'glossary_term.proposed', "
        "'{}'::jsonb, '{}'::jsonb FROM generate_series(1, 3)",
        TERM_ID,
    )
    sql(
        url,
        "INSERT INTO outbox (event_id, aggregate_type, aggregate_id, action, actor, after) "
        "SELECT gen_random_uuid(), 'glossary_import', gen_random_uuid()::text, "
        "'glossary_import.completed', '{}'::jsonb, "
        "jsonb_build_object('term_ids', jsonb_build_array(gen_random_uuid()::text)) "
        "FROM generate_series(1, 200)",
    )
    sql(url, "ANALYZE outbox")
    statement = history_statement(uuid.UUID(TERM_ID), before=None, limit=50)

    # The statement as the planner sees it with the values written in.
    literal = str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    plan = "\n".join(str(next(iter(row.values()))) for row in sql(url, "EXPLAIN " + literal))
    _assert_uses_indexes(plan)

    # A prepared statement may run on a generic plan (no values): the partial indexes must
    # still be chosen, which is why the aggregate types are constants in the SQL text.
    compiled = statement.compile(dialect=postgresql.psycopg.dialect())
    names = list(compiled.params)
    prepared = re.sub(
        r"%\((\w+)\)s", lambda match: f"${names.index(match.group(1)) + 1}", compiled.string
    )
    values = ", ".join(_quote(compiled.params[name]) for name in names)
    with psycopg.connect(url.replace("postgresql+psycopg://", "postgresql://")) as conn:
        conn.execute("SET plan_cache_mode = force_generic_plan")
        conn.execute(f"PREPARE history AS {prepared}")
        rows = conn.execute(f"EXPLAIN EXECUTE history({values})").fetchall()
    _assert_uses_indexes("\n".join(str(row[0]) for row in rows))


def _quote(value: object) -> str:
    return str(value) if isinstance(value, int) else "'" + str(value).replace("'", "''") + "'"


def _assert_uses_indexes(plan: str) -> None:
    assert TERM_INDEX in plan, plan
    assert IMPORT_INDEX in plan, plan
    assert "Seq Scan on outbox" not in plan, plan
