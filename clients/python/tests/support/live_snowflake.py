"""A driver-faithful fake of snowflake-connector-python 5.x for the Snowflake adapter's tests.

No Snowflake account is used anywhere. ``FakeSnowflakeConnection`` is what the adapter's
``connect`` factory returns; it records the keyword arguments it was opened with. Its cursors
(``FakeSnowflakeCursor``) copy the real cursor's method signatures (a fidelity test compares them
with ``inspect.signature``), record every statement, and answer by parsing each statement with
sqlglot and checking it against the gate template of its shape, so a statement the gate would
refuse, or a template that drifts from the statements the adapter builds, fails here first.
Errors are the real ``snowflake.connector.errors`` classes, and rows come back as Arrow tables
from ``fetch_arrow_batches()`` in the types the connector documents for the keywords the
connection was opened with (``arrow_number_to_decimal``, ``force_microsecond_precision``).

Doc-derived: the column names of the ``SHOW TABLES``, ``SHOW COLUMNS`` and ``DESCRIBE TABLE``
answers, the ``SHOW COLUMNS`` ``data_type`` JSON objects (``DOC_SHOW_COLUMNS``), the ``null?``
spellings and the error numbers are copied from Snowflake's documentation, not recorded from a
live account; they stay unconfirmed until real accounts exist.
"""

from __future__ import annotations

import itertools
import json
import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Self

import pyarrow as pa
import sqlglot
from pyarrow import Table
from snowflake.connector import errors

from contractum.sources.live import gate

DIALECT = "snowflake"

# Answer columns, in Snowflake's order (doc-derived).
SHOW_TABLES_FIELDS = (
    "created_on",
    "name",
    "database_name",
    "schema_name",
    "kind",
    "comment",
    "cluster_by",
    "rows",
    "bytes",
    "owner",
    "retention_time",
)
SHOW_COLUMNS_FIELDS = (
    "table_name",
    "schema_name",
    "column_name",
    "data_type",
    "null?",
    "default",
    "kind",
    "expression",
    "comment",
    "database_name",
    "autoincrement",
)
DESCRIBE_FIELDS = (
    "name",
    "type",
    "kind",
    "null?",
    "default",
    "primary key",
    "unique key",
    "check",
    "expression",
    "comment",
    "policy name",
    "privacy domain",
)

# Snowflake's "SQL execution canceled" (doc-derived error number and SQLSTATE).
CANCELED_ERRNO = 604
CANCELED_STATE = "57014"


@dataclass(frozen=True)
class FakeColumn:
    """One column: its ``SHOW COLUMNS`` ``data_type`` JSON and its ``DESCRIBE TABLE`` type."""

    name: str
    data_type: dict[str, Any]
    describe_type: str
    nullable: bool = True
    comment: str = ""


# Doc-derived SHOW COLUMNS data_type objects of the four kinds the tests use.
DOC_SHOW_COLUMNS: tuple[FakeColumn, ...] = (
    FakeColumn(
        "ID",
        {"type": "FIXED", "precision": 38, "scale": 0, "nullable": False},
        "NUMBER(38,0)",
        False,
    ),
    FakeColumn(
        "AMOUNT", {"type": "FIXED", "precision": 12, "scale": 2, "nullable": True}, "NUMBER(12,2)"
    ),
    FakeColumn(
        "CREATED",
        {"type": "TIMESTAMP_NTZ", "precision": 0, "scale": 9, "nullable": True},
        "TIMESTAMP_NTZ(9)",
    ),
    FakeColumn(
        "NOTE",
        {
            "type": "TEXT",
            "length": 16777216,
            "byteLength": 16777216,
            "nullable": True,
            "fixed": False,
        },
        "VARCHAR(16777216)",
    ),
)


def doc_rows(count: int = 3) -> dict[str, list[Any]]:
    """Plain Python values for the ``DOC_SHOW_COLUMNS`` columns (``count`` rows)."""
    import datetime as dt
    from decimal import Decimal

    start = dt.datetime(2026, 1, 1, 12, 0, 0, 123456)
    return {
        "ID": list(range(1, count + 1)),
        "AMOUNT": [Decimal(f"{index}.50") for index in range(1, count + 1)],
        "CREATED": [start + dt.timedelta(minutes=index) for index in range(count)],
        "NOTE": [f"note {index}" for index in range(count)],
    }


@dataclass
class FakeTable:
    """One table of the fake account: catalog spellings, columns and rows."""

    database: str
    schema: str
    name: str
    columns: tuple[FakeColumn, ...] = DOC_SHOW_COLUMNS
    rows: dict[str, list[Any]] = field(default_factory=doc_rows)


@dataclass
class FakeAccount:
    """What the fake Snowflake knows and how it misbehaves.

    ``fail`` maps a template id to an exception raised when a statement of that shape runs;
    ``stuck`` makes the sample statement wait in ``execute`` until it is aborted or the session
    closes; ``batch`` is the rows per Arrow batch, and ``batch_delay`` a pause before each batch
    after the first. ``show_rows`` replaces the row count of every ``SHOW`` answer (padding with
    filler rows) to reach Snowflake's 10,000-row output limit.
    """

    tables: list[FakeTable] = field(default_factory=list)
    current_schema: str | None = "PUBLIC"
    fail: dict[str, BaseException] = field(default_factory=dict)
    stuck: bool = False
    batch: int = 2
    batch_delay: float = 0.0
    show_rows: int | None = None
    connections: list[FakeSnowflakeConnection] = field(default_factory=list)


class FakeSnowflakeConnection:
    """A connection opened with ``kwargs``; ``statements`` lists every statement sent."""

    def __init__(self, account: FakeAccount, kwargs: dict[str, Any]) -> None:
        self.account = account
        self.kwargs = kwargs
        self.statements: list[str] = []
        self.cursors: list[FakeSnowflakeCursor] = []
        self.closed = threading.Event()
        self.close_calls: list[bool] = []
        self.aborted: list[str] = []
        self._ids = itertools.count(1)

    def cursor(self, cursor_class: Any = None) -> FakeSnowflakeCursor:
        if self.closed.is_set():
            raise errors.DatabaseError("Connection is closed", errno=251005)
        self.cursors.append(FakeSnowflakeCursor(self))
        return self.cursors[-1]

    def close(self, retry: bool = True) -> None:
        self.close_calls.append(retry)
        self.closed.set()

    def is_closed(self) -> bool:
        return self.closed.is_set()

    def next_query_id(self) -> str:
        return f"01b2c3d4-0000-0000-0000-{next(self._ids):012d}"


class FakeSnowflakeCursor:
    """A cursor with the real ``SnowflakeCursor`` signatures for the methods the adapter uses."""

    def __init__(self, conn: FakeSnowflakeConnection) -> None:
        self._conn = conn
        self.description: list[tuple[Any, ...]] | None = None
        self.sfqid: str | None = None
        self.closed = False
        self._rows: list[tuple[Any, ...]] = []
        self._table: pa.Table | None = None
        self._aborted = threading.Event()

    def execute(
        self,
        operation: str,
        parameters: Sequence[Any] | dict[str, Any] | None = None,
        _is_put_get: bool | None = None,
        num_statements: int | None = None,
        _skip_upload_on_content_match: bool = False,
        *,
        params: Sequence[Any] | dict[str, Any] | None = None,
        _force_qmark_paramstyle: bool = False,
        statement_parameters: dict[str, Any] | None = None,
        _statement_params: dict[str, Any] | None = None,
        file_stream: BinaryIO | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> Self:
        assert parameters is None and params is None, "SHOW and the sample take no parameters"
        assert not kwargs and _statement_params is None and file_stream is None
        assert statement_parameters is None and timeout is None
        conn = self._conn
        if conn.closed.is_set():
            raise errors.DatabaseError("Connection is closed", errno=251005)
        conn.statements.append(operation)
        template_id = _template_of(operation)
        gate.check(gate.Statement(template_id, DIALECT, operation))
        failure = conn.account.fail.get(template_id)
        if failure is not None:
            raise failure
        if template_id == "sf.sample":
            if conn.account.stuck:
                self._wait_until_stopped()
            self.sfqid = conn.next_query_id()
            self._table = self._sample(operation)
            self.description = [
                (name, 0, None, None, None, None, True) for name in self._table.column_names
            ]
            return self
        self.sfqid = conn.next_query_id()
        names, rows = self._answer(template_id, operation)
        self.description = [(name, 2, None, None, None, None, True) for name in names]
        self._rows = rows
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        rows, self._rows = self._rows, []
        return rows

    def fetch_arrow_batches(
        self,
        force_microsecond_precision: bool | None = None,
    ) -> Iterator[Table]:
        assert self._table is not None, "fetch_arrow_batches after a statement without rows"
        account = self._conn.account
        for index, batch in enumerate(self._table.to_batches(max_chunksize=account.batch)):
            if index and account.batch_delay:
                time.sleep(account.batch_delay)
            if self._conn.closed.is_set():
                raise errors.DatabaseError(
                    "Connection is closed while downloading the result", errno=251005
                )
            yield pa.Table.from_batches([batch])

    def abort_query(self, qid: str) -> bool:
        self._conn.aborted.append(qid)
        if qid != self.sfqid or self._table is not None:
            return False  # the query already finished: its rows are downloading
        self._aborted.set()
        return True

    def close(self) -> bool | None:
        self.closed = True
        return True

    # --- answers ------------------------------------------------------------------------------

    def _wait_until_stopped(self) -> None:
        """Hang like a statement on a warehouse that does not answer, until stopped."""
        self.sfqid = None  # the query id is known only once the statement returns
        conn = self._conn
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if conn.closed.is_set() or self._aborted.is_set():
                raise errors.ProgrammingError(
                    "SQL execution canceled", errno=CANCELED_ERRNO, sqlstate=CANCELED_STATE
                )
            time.sleep(0.01)
        raise AssertionError("the stuck statement was never stopped")

    def _answer(self, template_id: str, text: str) -> tuple[tuple[str, ...], list[tuple[Any, ...]]]:
        account = self._conn.account
        tree = sqlglot.parse_one(text, read=DIALECT)
        if template_id == "sf.tables":
            scope = tree.args.get("scope_kind")
            tables = [
                table
                for table in account.tables
                if scope == "DATABASE" or table.schema == account.current_schema
            ]
            rows = [_table_row(table) for table in tables]
            return SHOW_TABLES_FIELDS, _padded(rows, account.show_rows, SHOW_TABLES_FIELDS)
        if template_id == "sf.catalog":
            return SHOW_COLUMNS_FIELDS, self._catalog_rows(tree)
        table = self._table_named(tree.find(sqlglot.exp.Table))
        if template_id == "sf.columns":
            rows = [_column_row(table, column) for column in table.columns]
            return SHOW_COLUMNS_FIELDS, _padded(rows, account.show_rows, SHOW_COLUMNS_FIELDS)
        return DESCRIBE_FIELDS, [_describe_row(column) for column in table.columns]

    def _catalog_rows(self, tree: Any) -> list[tuple[Any, ...]]:
        """``SHOW COLUMNS IN SCHEMA`` or ``IN DATABASE``: every column of the tables in scope."""
        account = self._conn.account
        scope = tree.args["scope"]
        if tree.args.get("scope_kind") == "DATABASE":
            tables = [table for table in account.tables if table.database == scope.name]
        else:
            wanted = (scope.db, scope.name)
            tables = [table for table in account.tables if (table.database, table.schema) == wanted]
        rows = [_column_row(table, column) for table in tables for column in table.columns]
        return _padded(rows, account.show_rows, SHOW_COLUMNS_FIELDS)

    def _table_named(self, node: Any) -> FakeTable:
        wanted = (node.catalog, node.db, node.name)
        for table in self._conn.account.tables:
            if (table.database, table.schema, table.name) == wanted:
                return table
        raise errors.ProgrammingError(
            f"SQL compilation error: Table '{'.'.join(wanted)}' does not exist or not authorized.",
            errno=2003,
            sqlstate="42S02",
        )

    def _sample(self, text: str) -> pa.Table:
        tree = sqlglot.parse_one(text, read=DIALECT)
        table = self._table_named(tree.find(sqlglot.exp.Table))
        picked = [expression.name for expression in tree.expressions]
        limit = int(tree.args["limit"].expression.name)
        kwargs = self._conn.kwargs
        by_name = {column.name: column for column in table.columns}
        arrays = {}
        for name in picked:
            column = by_name[name]
            values = table.rows[name][:limit]
            arrays[name] = pa.array(values, _driver_type(column, kwargs))
        return pa.table(arrays)


def _template_of(text: str) -> str:
    """The gate template a statement of this shape belongs to."""
    tree = sqlglot.parse_one(text, read=DIALECT)
    root = type(tree).__name__
    if root == "Show":
        if str(tree.this).upper() == "COLUMNS" and tree.args.get("scope_kind") != "TABLE":
            return "sf.catalog"
        return {"TABLES": "sf.tables", "COLUMNS": "sf.columns"}[str(tree.this).upper()]
    return {"Describe": "sf.describe", "Select": "sf.sample"}[root]


def _driver_type(column: FakeColumn, kwargs: dict[str, Any]) -> pa.DataType:
    """The Arrow type the connector hands over for ``column`` (doc-derived)."""
    kind = column.data_type["type"]
    if kind == "FIXED":
        precision, scale = column.data_type["precision"], column.data_type["scale"]
        if kwargs.get("arrow_number_to_decimal"):
            return pa.decimal128(precision, scale)
        return pa.int64() if scale == 0 else pa.float64()
    if kind == "TIMESTAMP_NTZ":
        return pa.timestamp("us" if kwargs.get("force_microsecond_precision") else "ns")
    if kind == "TEXT":
        return pa.string()
    raise AssertionError(f"the fake has no Arrow type for {kind}")


def _table_row(table: FakeTable) -> tuple[Any, ...]:
    return (
        "2026-01-01 00:00:00.000 -0800",
        table.name,
        table.database,
        table.schema,
        "TABLE",
        "",
        "",
        len(next(iter(table.rows.values()), [])),
        1024,
        "SYSADMIN",
        "1",
    )


def _column_row(table: FakeTable, column: FakeColumn) -> tuple[Any, ...]:
    return (
        table.name,
        table.schema,
        column.name,
        json.dumps(column.data_type),
        "true" if column.nullable else "false",
        "",
        "COLUMN",
        "",
        column.comment,
        table.database,
        "",
    )


def _describe_row(column: FakeColumn) -> tuple[Any, ...]:
    nullable = "Y" if column.nullable else "N"
    return (column.name, column.describe_type, "COLUMN", nullable, None, "N", "N") + (
        None,
        None,
        None,
        None,
        None,
    )


def _padded(
    rows: list[tuple[Any, ...]], count: int | None, names: tuple[str, ...]
) -> list[tuple[Any, ...]]:
    if count is None:
        return rows
    filler = tuple(f"FILLER_{index}" for index in range(len(names)))
    return (rows + [filler] * count)[:count]


__all__ = [
    "CANCELED_ERRNO",
    "CANCELED_STATE",
    "DESCRIBE_FIELDS",
    "DOC_SHOW_COLUMNS",
    "SHOW_COLUMNS_FIELDS",
    "SHOW_TABLES_FIELDS",
    "FakeAccount",
    "FakeColumn",
    "FakeSnowflakeConnection",
    "FakeSnowflakeCursor",
    "FakeTable",
    "doc_rows",
]
