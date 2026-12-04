"""Hostile table names never reach SQL text, and schema-only provably reads no row (spy cursor).

``PostgresSource`` gets a fake psycopg connection through its ``connect`` factory, wrapped in the
``SpyConnection`` from ``support.live_spy``. The fake answers only the adapter's registered
statement texts from an in-memory catalog (any other text fails the test), so the spy's record is
the full list of what the adapter would send to a real server.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Self

import pytest
from support.drivers import require_driver
from support.live_spy import SpyConnection, statements_of

from contractum.errors import SourceError, UsageError
from contractum.sources import load_dataset
from contractum.sources.live import SampleLimits, gate
from contractum.sources.live.spec import parse_source
from contractum.testing import TestOptions, run_test

psycopg = require_driver("psycopg")
sqlglot = require_driver("sqlglot")

from contractum.sources.live import postgres as pg  # noqa: E402  (needs the postgres extra)

_SYSTEM = ("pg_catalog", "information_schema", "pg_toast")


@dataclass
class _Relation:
    schema: str
    name: str
    oid: int
    columns: list[tuple[str, str, bool]] = field(
        default_factory=lambda: [("id", "int4", True), ("amount", "float8", False)]
    )
    rows: list[tuple[Any, ...]] = field(default_factory=lambda: [(1, 1.5), (2, 2.5), (3, 3.5)])


class _Catalog:
    """Answers the adapter's statement texts from in-memory relations; refuses any other text."""

    def __init__(self, *relations: _Relation) -> None:
        self.relations = list(relations)

    def answer(self, text: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        user = [rel for rel in self.relations if rel.schema not in _SYSTEM]
        if text == pg._RESOLVE_IN_SCHEMA:
            table, schema = params
            return [_row(rel) for rel in user if rel.name == table and rel.schema == schema]
        if text == pg._RESOLVE_ANY_SCHEMA:
            return [_row(rel) for rel in user if rel.name == params[0]]
        if text == pg._NAMES_IN_SCHEMA:
            return [_row(rel) for rel in user if rel.schema == params[0]]
        if text == pg._NAMES_ANY_SCHEMA:
            return [_row(rel) for rel in user]
        if text == pg._COLUMNS:
            (rel,) = [rel for rel in self.relations if rel.oid == params[0]]
            return [
                (name, typname, "N", "b", -1, None, -1, notnull)
                for name, typname, notnull in rel.columns
            ]
        return self._sample(text)

    def _sample(self, text: str) -> list[tuple[Any, ...]]:
        tree = sqlglot.parse_one(text, read="postgres")
        assert type(tree).__name__ == "Select", f"unexpected statement: {text}"
        table = tree.find(sqlglot.exp.Table)
        (rel,) = [r for r in self.relations if (r.schema, r.name) == (table.db, table.name)]
        names = [column[0] for column in rel.columns]
        picked = [names.index(expression.name) for expression in tree.expressions]
        limit = int(tree.args["limit"].expression.name)
        return [tuple(row[index] for index in picked) for row in rel.rows[:limit]]


def _row(rel: _Relation) -> tuple[str, str, int]:
    return (rel.schema, rel.name, rel.oid)


class _FakeCursor:
    # An AdaptContext too: the gate renders the composed query against the cursor.
    connection = None
    adapters = psycopg.adapters

    def __init__(self, catalog: _Catalog, name: str | None = None) -> None:
        self._catalog = catalog
        self.name = name
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, query: Any, params: Any = None) -> None:
        text = query.as_string(self) if hasattr(query, "as_string") else query
        self._rows = self._catalog.answer(text, tuple(params or ()))

    def fetchall(self) -> list[tuple[Any, ...]]:
        rows, self._rows = self._rows, []
        return rows

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        rows, self._rows = self._rows[:size], self._rows[size:]
        return rows

    def close(self) -> None:
        self._rows = []

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None


class _FakeConnection:
    # What psycopg needs to render a composed query without a server (an AdaptContext).
    connection = None
    adapters = psycopg.adapters

    def __init__(self, catalog: _Catalog) -> None:
        self.catalog = catalog
        self.read_only = False
        self.closed = False
        self.cursor_names: list[str | None] = []
        self.rollbacks = 0

    def cursor(self, name: str | None = None) -> _FakeCursor:
        self.cursor_names.append(name)
        return _FakeCursor(self.catalog, name)

    def rollback(self) -> None:
        self.rollbacks += 1

    def cancel_safe(self, timeout: float = 30.0) -> None:
        return None

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def open_source(monkeypatch: pytest.MonkeyPatch) -> Callable[..., tuple[Any, SpyConnection]]:
    """Open a PostgresSource on a fake catalog; return it with the spy that records its SQL."""
    monkeypatch.delenv("PGSERVICE", raising=False)

    def open_(*relations: _Relation) -> tuple[Any, SpyConnection]:
        spy = SpyConnection(_FakeConnection(_Catalog(*relations)))
        given: dict[str, Any] = {}

        def connect(**kwargs: Any) -> SpyConnection:
            given.update(kwargs)
            return spy

        source = pg.PostgresSource(
            parse_source("postgresql://reader@db.example:5432/shop"), connect=connect
        )
        assert given == {}  # the connection opens on first use
        source.open()
        assert given["dbname"] == "shop"
        assert spy.read_only is True
        return source, spy

    return open_


_ORDERS = _Relation("public", "orders", 101)

_HOSTILE = [
    pytest.param("orders; DROP TABLE x", id="stacked-drop"),
    pytest.param('o"rders', id="stray-quote"),
    pytest.param('"orders"; DROP TABLE x', id="text-after-quote"),
    pytest.param("a.b.c.d", id="four-parts"),
    pytest.param("x" * 200, id="over-long"),
    pytest.param("x\x00y", id="nul"),
    pytest.param("--x", id="line-comment"),
    pytest.param("orders/* c */", id="block-comment"),
    pytest.param("'; DELETE FROM orders; --", id="quote-escape"),
    pytest.param("orders\u202e", id="bidi-override"),
]


@pytest.mark.parametrize("candidate", _HOSTILE)
def test_a_hostile_name_never_reaches_a_statement(
    open_source: Callable[..., tuple[Any, SpyConnection]], candidate: str
) -> None:
    source, spy = open_source(_ORDERS)

    with pytest.raises((UsageError, SourceError)) as caught:
        source.resolve([candidate])

    if isinstance(caught.value, SourceError):
        assert caught.value.code == "not-found"
    lookups = {pg._RESOLVE_ANY_SCHEMA, pg._NAMES_ANY_SCHEMA}
    assert set(statements_of(spy)) <= lookups
    assert all(candidate not in text for text in statements_of(spy))


@pytest.mark.parametrize("candidate", ['o"rders', "a.b.c.d", "x" * 200, "x\x00y"])
def test_a_malformed_name_is_refused_before_any_statement(
    open_source: Callable[..., tuple[Any, SpyConnection]], candidate: str
) -> None:
    source, spy = open_source(_ORDERS)

    with pytest.raises(UsageError):
        source.resolve([candidate])

    assert spy.statements == []


def test_a_hostile_name_goes_to_the_catalog_only_as_a_bound_parameter(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)

    with pytest.raises(SourceError, match="no table or view named"):
        source.resolve(["orders; DROP TABLE x"])

    assert spy.statements[0] == (pg._RESOLVE_ANY_SCHEMA, ("orders; DROP TABLE x",))


def test_a_catalog_table_with_a_hostile_name_is_quoted_as_one_identifier(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    hostile = 'x"; DROP TABLE orders; --'
    source, spy = open_source(_Relation("public", hostile, 7))

    ref = source.resolve([f'"{hostile.replace(chr(34), chr(34) * 2)}"'])
    result = source.read(ref, ["id"], SampleLimits(5, 60))

    sample = statements_of(spy)[-1]
    assert sample == 'SELECT "id" FROM "public"."x""; DROP TABLE orders; --" LIMIT 6'
    tree = sqlglot.parse_one(sample, read="postgres")
    assert [table.name for table in tree.find_all(sqlglot.exp.Table)] == [hostile]
    assert result.table.column("id").to_pylist() == [1, 2, 3]


def test_schema_only_sends_only_catalog_statements(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)

    loaded = load_dataset(source, object_name="orders", schema_only=True)

    assert loaded.schema.names == ["id", "amount"]
    assert statements_of(spy) == [pg._RESOLVE_ANY_SCHEMA, pg._COLUMNS]
    for text in statements_of(spy):
        tree = sqlglot.parse_one(text, read="postgres")
        assert {table.db for table in tree.find_all(sqlglot.exp.Table)} == {"pg_catalog"}


def test_a_sample_selects_exactly_the_referenced_resolved_columns(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)

    loaded = load_dataset(source, object_name="orders", columns=["AMOUNT", "id"], ignore_case=True)

    samples = [text for text in statements_of(spy) if text.startswith('SELECT "')]
    assert samples == ['SELECT "amount", "id" FROM "public"."orders" LIMIT 10001']
    assert loaded.table.column_names == ["amount", "id"]
    # The sample runs on a named (server-side) cursor; its transaction ends after the read.
    assert spy.wrapped.cursor_names == [None, None, "contractum_sample_1"]
    assert spy.wrapped.rollbacks == 1


def test_no_referenced_column_reads_the_window_through_the_first_column_only(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)

    loaded = load_dataset(source, object_name="orders", columns=[], limit=2)

    assert statements_of(spy)[-1] == 'SELECT "id" FROM "public"."orders" LIMIT 3'
    assert loaded.table.num_rows == 2
    assert loaded.table.column_names == []
    assert loaded.partial


def test_a_table_without_any_column_sends_no_sample_and_is_partial(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_Relation("public", "empty", 9, columns=[], rows=[]))

    result = source.read(source.resolve(["empty"]), [], SampleLimits(10_000, 60))

    assert statements_of(spy) == [pg._RESOLVE_ANY_SCHEMA, pg._COLUMNS]
    assert (result.rows_read, result.partial, result.stop_reason) == (0, True, None)


def test_a_contract_without_columns_runs_on_the_first_column_window(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)
    contract = {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": "shop.orders",
        "version": "1.0.0",
        "status": "active",
        "schema": [{"name": "orders", "logicalType": "object"}],
    }

    report = run_test(contract, source, options=TestOptions(extra="allow"))

    assert statements_of(spy)[-1] == 'SELECT "id" FROM "public"."orders" LIMIT 10001'
    assert report.dataset.rows_tested == 3


def test_every_recorded_statement_passes_the_gate(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS, _Relation("sales", "Orders", 102))

    load_dataset(source, object_name="sales.ORDERS", columns=["id"])

    templates = ["pg.resolve", "pg.names", "pg.columns", "pg.sample"]
    assert len(spy.statements) == len(templates)
    for template_id, text in zip(templates, statements_of(spy), strict=True):
        gate.check(gate.Statement(template_id, "postgres", text))


def _resolve(
    open_source: Callable[..., tuple[Any, SpyConnection]],
    names: Sequence[str],
    candidate: str,
) -> Any:
    relations = [_Relation("public", name, 200 + index) for index, name in enumerate(names)]
    source, _ = open_source(*relations)
    return source.resolve([candidate])


def test_an_exact_spelling_wins_over_case_variants(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    ref = _resolve(open_source, ["Orders", "orders"], "orders")

    assert ref.parts == ("public", "orders")


def test_two_case_variants_are_an_ambiguous_name_naming_both(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    with pytest.raises(SourceError) as caught:
        _resolve(open_source, ["Orders", "orders"], "ORDERS")

    assert caught.value.code == "ambiguous-name"
    assert "public.Orders" in str(caught.value)
    assert "public.orders" in str(caught.value)


def test_one_case_insensitive_match_is_used_with_casefold(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    assert _resolve(open_source, ["Orders"], "ORDERS").parts == ("public", "Orders")
    assert _resolve(open_source, ["straße"], "STRASSE").parts == ("public", "straße")


def test_no_unicode_normalisation_is_applied(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    with pytest.raises(SourceError) as caught:
        _resolve(open_source, ["café"], "café")

    assert caught.value.code == "not-found"


def test_zero_matches_is_not_found_naming_every_candidate(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, _ = open_source(_ORDERS)

    with pytest.raises(SourceError) as caught:
        source.resolve(["orders_x", "Orders X"])

    assert caught.value.code == "not-found"
    assert "'orders_x' or 'Orders X'" in str(caught.value)


def test_a_schema_object_without_any_name_asks_for_table(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)

    with pytest.raises(UsageError) as caught:
        load_dataset(source, object_name=("", ""))

    assert "--table" in (caught.value.hint or "")
    assert spy.statements == []


def test_the_spy_hands_executemany_and_attributes_to_the_wrapped_object() -> None:
    class _Many:
        def __init__(self) -> None:
            self.sent: list[Any] = []

        def executemany(self, query: str, seq: Any) -> None:
            self.sent.append((query, list(seq)))

    class _Conn:
        def __init__(self) -> None:
            self.many = _Many()
            self.flag = False

        def cursor(self) -> _Many:
            return self.many

    conn = _Conn()
    spy = SpyConnection(conn)

    spy.cursor().executemany("INSERT INTO t VALUES (%s)", [(1,), (2,)])
    spy.flag = True

    assert statements_of(spy) == ["INSERT INTO t VALUES (%s)"] * 2
    assert spy.statements[1] == ("INSERT INTO t VALUES (%s)", (2,))
    assert conn.flag is True
    assert spy.wrapped is conn
