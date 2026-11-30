"""Read-only and injection safety against a real PostgreSQL 18 (the ``postgres`` fixture).

Names that need quoting (double quotes, brackets, backticks, dots, non-ASCII letters) are read
back correctly; a hostile contract name changes nothing; the session itself refuses a write sent
around the gate; and a spy on the real connection shows only catalog statements and one sample.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from support.drivers import require_driver
from support.live_spy import SpyConnection, statements_of

from contractum.errors import SourceError
from contractum.sources import load_dataset
from contractum.sources.live import SampleLimits, gate
from contractum.sources.live.spec import parse_source

psycopg = require_driver("psycopg")
sqlglot = require_driver("sqlglot")

from contractum.sources.live.postgres import PostgresSource  # noqa: E402  (postgres extra)

_SCHEMA = "Sales.EU"
_TABLE = 'Weird "Name"'
_COLUMNS = ("col]x", "straße", "back`tick")
_ROWS = [(1, "Straße", "a"), (2, "Größe", "b")]
_CANDIDATE = '"Sales.EU"."Weird ""Name"""'


def _admin(postgres: dict[str, Any]) -> Any:
    return psycopg.connect(
        host=postgres["host"],
        port=postgres["port"],
        dbname="postgres",
        user="postgres",
        password=postgres["password"],
        autocommit=True,
    )


@pytest.fixture(scope="module")
def weird(postgres: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The container, plus a table whose schema, table and column names all need quoting."""
    ident = psycopg.sql.Identifier
    with _admin(postgres) as conn:
        conn.execute(psycopg.sql.SQL("CREATE SCHEMA {}").format(ident(_SCHEMA)))
        conn.execute(
            psycopg.sql.SQL("CREATE TABLE {}.{} ({} integer NOT NULL, {} text, {} text)").format(
                ident(_SCHEMA), ident(_TABLE), *(ident(name) for name in _COLUMNS)
            )
        )
        for row in _ROWS:
            conn.execute(
                psycopg.sql.SQL("INSERT INTO {}.{} VALUES (%s, %s, %s)").format(
                    ident(_SCHEMA), ident(_TABLE)
                ),
                row,
            )
    yield postgres


@pytest.fixture
def open_source(
    weird: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[], tuple[PostgresSource, SpyConnection]]]:
    """Open the adapter on the container through a spy on its real psycopg connection."""
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", weird["password"])
    url = f"postgresql://postgres@{weird['host']}:{weird['port']}/postgres"
    opened: list[PostgresSource] = []

    def open_() -> tuple[PostgresSource, SpyConnection]:
        spies: list[SpyConnection] = []

        def connect(**kwargs: Any) -> SpyConnection:
            spies.append(SpyConnection(psycopg.connect(**kwargs)))
            return spies[0]

        source = PostgresSource(parse_source(url), connect=connect)
        source.open()
        opened.append(source)
        return source, spies[0]

    yield open_
    for source in opened:
        source.close()


def test_names_that_need_quoting_resolve_and_read_back(
    open_source: Callable[[], tuple[PostgresSource, SpyConnection]],
) -> None:
    source, spy = open_source()

    ref = source.resolve([_CANDIDATE])
    schema = source.schema(ref)
    result = source.read(ref, list(_COLUMNS), SampleLimits(10_000, 60))

    assert ref.parts == (_SCHEMA, _TABLE)
    assert schema.names == list(_COLUMNS)
    assert not schema.field("col]x").nullable
    assert result.table.to_pylist() == [dict(zip(_COLUMNS, row, strict=True)) for row in _ROWS]
    assert not result.partial
    assert statements_of(spy)[-1] == (
        'SELECT "col]x", "straße", "back`tick" FROM "Sales.EU"."Weird ""Name""" LIMIT 10001'
    )


def test_a_case_variant_of_the_table_name_resolves_to_the_catalog_spelling(
    open_source: Callable[[], tuple[PostgresSource, SpyConnection]],
) -> None:
    source, _ = open_source()

    ref = source.resolve(['"Sales.EU"."WEIRD ""NAME"""'])

    assert ref.parts == (_SCHEMA, _TABLE)


def test_a_session_write_around_the_gate_is_refused_by_postgres(
    open_source: Callable[[], tuple[PostgresSource, SpyConnection]],
) -> None:
    source, spy = open_source()
    load_dataset(source, object_name="public.orders", columns=["id"])
    raw = spy.wrapped

    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        raw.execute("CREATE TABLE public.written_by_contractum (a integer)")
    raw.rollback()

    for template_id, text in zip(
        ["pg.resolve", "pg.columns", "pg.sample"], statements_of(spy), strict=True
    ):
        assert type(sqlglot.parse_one(text, read="postgres")).__name__ == "Select"
        gate.check(gate.Statement(template_id, "postgres", text))


def test_schema_only_sends_only_catalog_statements(
    open_source: Callable[[], tuple[PostgresSource, SpyConnection]],
) -> None:
    source, spy = open_source()

    loaded = load_dataset(source, object_name=_CANDIDATE, schema_only=True)

    assert loaded.schema.names == list(_COLUMNS)
    assert len(spy.statements) == 2
    for text in statements_of(spy):
        tree = sqlglot.parse_one(text, read="postgres")
        assert {table.db for table in tree.find_all(sqlglot.exp.Table)} == {"pg_catalog"}


def test_a_hostile_contract_name_finds_nothing_and_changes_nothing(
    weird: dict[str, Any],
    open_source: Callable[[], tuple[PostgresSource, SpyConnection]],
) -> None:
    source, spy = open_source()
    hostile = "orders; DROP TABLE public.orders"

    with pytest.raises(SourceError) as caught:
        source.resolve([hostile])

    assert caught.value.code == "not-found"
    assert all(hostile not in text for text in statements_of(spy))
    with _admin(weird) as conn:
        assert conn.execute("SELECT count(*) FROM public.orders").fetchone() == (3,)


def test_no_referenced_column_reads_through_the_first_column(
    open_source: Callable[[], tuple[PostgresSource, SpyConnection]],
) -> None:
    source, spy = open_source()

    loaded = load_dataset(source, object_name="public.orders", columns=[])

    assert statements_of(spy)[-1] == 'SELECT "id" FROM "public"."orders" LIMIT 10001'
    assert loaded.table.num_rows == 3
    assert loaded.rows_total == 3
