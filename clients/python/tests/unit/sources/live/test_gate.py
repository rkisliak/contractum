"""The statement gate: the fixed templates pass, every known way to smuggle a write is refused."""

from __future__ import annotations

from typing import Any

import pytest

from contractum.errors import SourceError
from contractum.sources.live import gate
from contractum.sources.live import postgres as pg

_SAMPLE = 'SELECT "id", "amount" FROM "public"."orders" LIMIT 10001'


@pytest.mark.parametrize(
    ("template_id", "text"),
    [
        ("pg.resolve", pg._RESOLVE_IN_SCHEMA),
        ("pg.resolve", pg._RESOLVE_ANY_SCHEMA),
        ("pg.names", pg._NAMES_IN_SCHEMA),
        ("pg.names", pg._NAMES_ANY_SCHEMA),
        ("pg.columns", pg._COLUMNS),
        ("pg.sample", _SAMPLE),
    ],
)
def test_every_postgres_template_passes(template_id: str, text: str) -> None:
    gate.check(gate.Statement(template_id, "postgres", text))


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x", "refused"),
        ('SELECT "a" INTO newt FROM "t"', "INTO or a row lock"),
        ('SELECT "a" FROM "t" FOR UPDATE', "INTO or a row lock"),
        ("SELECT pg_terminate_backend(1)", "function Anonymous"),
        ('SELECT lower("a") FROM "t" LIMIT 1', "function Lower"),
        ("SHOW search_path", "a command"),
        ('SELECT "a" FROM "t" LIMIT 1; DROP TABLE "t"', "not a single statement"),
        ('SELECT "a" FROM "t" LIMIT (SELECT 1)', "Subquery"),
        ('SELECT "a" FROM "t" WHERE "a" = 1 LIMIT 1', "Where"),
        ("SELECT (", "cannot parse"),
    ],
)
def test_a_statement_outside_its_template_is_refused(text: str, reason: str) -> None:
    with pytest.raises(SourceError, match=reason):
        gate.check(gate.Statement("pg.sample", "postgres", text))


def test_an_unknown_template_is_refused() -> None:
    with pytest.raises(SourceError, match="unknown template"):
        gate.check(gate.Statement("pg.anything", "postgres", _SAMPLE))


class _Cursor:
    def __init__(self) -> None:
        self.sent: list[tuple[Any, Any]] = []

    def execute(self, query: Any, params: Any = None) -> None:
        self.sent.append((query, params))


class _Composed:
    def __init__(self, text: str) -> None:
        self.text = text

    def as_string(self, context: Any) -> str:
        return self.text


def test_execute_readonly_sends_the_checked_statement_with_its_parameters() -> None:
    cursor = _Cursor()
    statement = gate.Statement("pg.columns", "postgres", pg._COLUMNS, (42,))
    composed = _Composed(pg._COLUMNS)

    gate.execute_readonly(cursor, statement, composed)

    assert cursor.sent == [(composed, (42,))]


def test_execute_readonly_refuses_before_sending() -> None:
    cursor = _Cursor()

    with pytest.raises(SourceError):
        gate.execute_readonly(cursor, gate.Statement("pg.sample", "postgres", "DROP TABLE t"))

    assert cursor.sent == []


def test_execute_readonly_refuses_a_composed_query_that_renders_other_text() -> None:
    cursor = _Cursor()
    statement = gate.Statement("pg.sample", "postgres", _SAMPLE)

    with pytest.raises(SourceError, match="text changed"):
        gate.execute_readonly(cursor, statement, _Composed('DROP TABLE "orders"'))

    assert cursor.sent == []
