"""Driver-faithful fakes of databricks-sql-connector 4.x and of a Databricks Spark session.

No Databricks workspace is used anywhere. ``FakeDatabricksConnection`` is what the adapter's
``connect`` factory returns; it records the keyword arguments it was opened with. Its cursors
(``FakeDatabricksCursor``) copy the real cursor's method signatures (a fidelity test compares them
with ``inspect.signature``), record every statement with its named parameters, and answer by
parsing each statement with sqlglot and checking it against the gate template of its shape, so a
statement the gate would refuse, or a template that drifts from the statements the adapter builds,
fails here first. Errors are the real ``databricks.sql.exc`` classes, plus a raw
``urllib3.exceptions.MaxRetryError`` (the connector lets one escape on a network failure), and
rows come back as Arrow tables from ``fetchmany_arrow``.

``FakeSparkSession`` stands in for the active session of a Databricks notebook or job (Task 2 of
the Databricks plan): ``catalog.listTables``, ``table(name).schema`` (a ``StructType`` with
``jsonValue()``), ``sql(text)`` returning a DataFrame with ``toArrow()`` / ``toPandas()``, and
``interruptAll`` / tags. ``install_spark`` puts a fake ``pyspark.sql`` module into
``sys.modules`` whose ``SparkSession.getActiveSession()`` returns it.

Doc-derived: the column names of the information schema views, the ``DESCRIBE TABLE EXTENDED ...
AS JSON`` document (``json_metadata`` with ``columns[].name/type/nullable``), the Arrow types the
connector hands over and the Spark JSON schema format are copied from the Databricks and Spark
documentation, not recorded from a live workspace; they stay unconfirmed until real accounts exist.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import types
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Self

import pyarrow as pa
import sqlglot
from databricks.sql import exc
from urllib3.exceptions import MaxRetryError

from contractum.sources.live import gate

DIALECT = "databricks"
UTC = "Etc/UTC"


@dataclass(frozen=True)
class FakeColumn:
    """One column: its ``AS JSON`` type object, its ``full_data_type`` text, its Spark JSON type
    and the Arrow type the connector hands its values over in."""

    name: str
    type: dict[str, Any]
    full_data_type: str
    spark: Any
    arrow: pa.DataType
    nullable: bool = True
    comment: str | None = None


DOC_COLUMNS: tuple[FakeColumn, ...] = (
    FakeColumn("id", {"name": "bigint"}, "bigint", "long", pa.int64(), nullable=False),
    FakeColumn(
        "amount",
        {"name": "decimal", "precision": 12, "scale": 2},
        "decimal(12,2)",
        "decimal(12,2)",
        pa.decimal128(12, 2),
    ),
    FakeColumn(
        "created", {"name": "timestamp_ltz"}, "timestamp", "timestamp", pa.timestamp("us", UTC)
    ),
    FakeColumn(
        "tags",
        {"name": "array", "element_type": {"name": "string"}, "element_nullable": True},
        "array<string>",
        {"type": "array", "elementType": "string", "containsNull": True},
        pa.list_(pa.string()),
    ),
    FakeColumn(
        "address",
        {
            "name": "struct",
            "fields": [{"name": "city", "type": {"name": "string"}, "nullable": False}],
        },
        "struct<city:string NOT NULL>",
        {
            "type": "struct",
            "fields": [{"name": "city", "type": "string", "nullable": False, "metadata": {}}],
        },
        pa.struct([pa.field("city", pa.string(), nullable=False)]),
    ),
)


def doc_rows(count: int = 3) -> dict[str, list[Any]]:
    """Plain Python values for the ``DOC_COLUMNS`` columns (``count`` rows)."""
    import datetime as dt
    from decimal import Decimal

    start = dt.datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=dt.UTC)
    return {
        "id": list(range(1, count + 1)),
        "amount": [Decimal(f"{index}.50") for index in range(1, count + 1)],
        "created": [start + dt.timedelta(minutes=index) for index in range(count)],
        "tags": [[f"t{index}"] for index in range(count)],
        "address": [{"city": f"city {index}"} for index in range(count)],
    }


@dataclass
class FakeTable:
    """One table of the fake workspace: catalog spellings, columns and rows."""

    catalog: str
    schema: str
    name: str
    columns: tuple[FakeColumn, ...] = DOC_COLUMNS
    rows: dict[str, list[Any]] = field(default_factory=doc_rows)

    def arrow(self, names: list[str], limit: int) -> pa.Table:
        by_name = {column.name: column for column in self.columns}
        return pa.table(
            {name: pa.array(self.rows[name][:limit], by_name[name].arrow) for name in names}
        )


@dataclass
class FakeWorkspace:
    """What the fake Databricks knows and how it misbehaves.

    ``fail`` maps a template id to an exception raised when a statement of that shape runs;
    ``connect_error`` is raised by connect; ``describe_json`` False makes ``DESCRIBE ... AS JSON``
    fail like a runtime older than 16.2, and ``json_metadata`` replaces its answer text;
    ``stuck`` makes the sample statement wait in ``execute`` until it is cancelled (the statement
    then ends with no rows, as a cancelled Thrift operation does); ``batch`` is the most rows per
    Arrow batch, ``batch_delay`` a pause before each batch after the first.
    """

    tables: list[FakeTable] = field(default_factory=list)
    fail: dict[str, BaseException] = field(default_factory=dict)
    connect_error: BaseException | None = None
    describe_json: bool = True
    json_metadata: str | None = None
    stuck: bool = False
    batch: int = 2
    batch_delay: float = 0.0
    connections: list[FakeDatabricksConnection] = field(default_factory=list)

    def connect(self, **kwargs: Any) -> FakeDatabricksConnection:
        """``databricks.sql.connect``: refuses a call without a token or provider, like the
        connector would start a browser sign-in then."""
        assert kwargs.get("access_token") or kwargs.get("credentials_provider"), (
            "the connector would fall back to browser sign-in"
        )
        if self.connect_error is not None:
            raise self.connect_error
        self.connections.append(FakeDatabricksConnection(self, kwargs))
        return self.connections[-1]


def max_retry_error(text: str) -> MaxRetryError:
    """The raw urllib3 error the connector lets escape when the workspace cannot be reached."""
    return MaxRetryError(None, "/sql/1.0/warehouses/abc", reason=OSError(text))  # type: ignore[arg-type]


class FakeDatabricksConnection:
    """A connection opened with ``kwargs``; ``statements`` lists every statement sent."""

    def __init__(self, workspace: FakeWorkspace, kwargs: dict[str, Any]) -> None:
        self.workspace = workspace
        self.kwargs = kwargs
        self.statements: list[tuple[str, dict[str, Any] | None]] = []
        self.cursors: list[FakeDatabricksCursor] = []
        self.closed = threading.Event()

    def cursor(
        self,
        arraysize: int = 100000,
        buffer_size_bytes: int = 104857600,
        row_limit: int | None = None,
    ) -> FakeDatabricksCursor:
        if self.closed.is_set():
            raise exc.InterfaceError("Cannot create cursor from closed connection")
        self.cursors.append(FakeDatabricksCursor(self))
        return self.cursors[-1]

    def close(self) -> None:
        self.closed.set()


class FakeDatabricksCursor:
    """A cursor with the real ``Cursor`` signatures for the methods the adapter uses."""

    def __init__(self, conn: FakeDatabricksConnection) -> None:
        self._conn = conn
        self.description: list[tuple[Any, ...]] | None = None
        self.closed = False
        self.cancelled = threading.Event()
        self._rows: list[tuple[Any, ...]] = []
        self._table: pa.Table | None = None
        self._offset = 0

    def execute(
        self,
        operation: str,
        parameters: Any = None,
        enforce_embedded_schema_correctness: bool = False,
        input_stream: BinaryIO | None = None,
        query_tags: dict[str, str | None] | None = None,
    ) -> Self:
        assert input_stream is None and query_tags is None
        conn = self._conn
        if conn.closed.is_set():
            raise exc.InterfaceError("Cannot execute on a closed connection")
        conn.statements.append((operation, parameters))
        template_id = template_of(operation)
        gate.check(gate.Statement(template_id, DIALECT, operation, parameters or ()))
        _check_parameters(operation, parameters)
        workspace = conn.workspace
        failure = workspace.fail.get(template_id)
        if failure is not None:
            raise failure
        if template_id == "dbx.sample":
            if workspace.stuck:
                self._wait_until_cancelled()
                self._table = pa.table({})
                return self
            self._table = self._sample(operation)
            self.description = [(name, "string") for name in self._table.column_names]
            return self
        names, rows = self._answer(template_id, operation, parameters or {})
        self.description = [(name, "string", None, None, None, None, None) for name in names]
        self._rows = rows
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        rows, self._rows = self._rows, []
        return rows

    def fetchmany_arrow(self, size: int) -> pa.Table:
        assert self._table is not None, "fetchmany_arrow after a statement without rows"
        workspace = self._conn.workspace
        if self._offset and workspace.batch_delay:
            time.sleep(workspace.batch_delay)
        if self.cancelled.is_set():
            return self._table.slice(0, 0)
        take = min(size, workspace.batch)
        piece = self._table.slice(self._offset, take)
        self._offset += piece.num_rows
        return piece

    def cancel(self) -> None:
        self.cancelled.set()

    def close(self) -> None:
        self.closed = True

    # --- answers ------------------------------------------------------------------------------

    def _wait_until_cancelled(self) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.cancelled.is_set() or self._conn.closed.is_set():
                return
            time.sleep(0.01)
        raise AssertionError("the stuck statement was never cancelled")

    def _answer(
        self, template_id: str, text: str, params: dict[str, Any]
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        workspace = self._conn.workspace
        tree = sqlglot.parse_one(text, read=DIALECT)
        catalog = tree.find(sqlglot.exp.Table).catalog
        if template_id == "dbx.describe_json":
            if not workspace.describe_json:
                raise exc.ServerOperationError(
                    "[PARSE_SYNTAX_ERROR] Syntax error at or near 'JSON'.", {}
                )
            table = self._table_named(tree.find(sqlglot.exp.Table))
            return ["json_metadata"], [(workspace.json_metadata or describe_json(table),)]
        picked = [expression.name for expression in tree.expressions]
        tables = [table for table in workspace.tables if table.catalog == catalog]
        if template_id == "dbx.tables":
            rows = [
                {"table_schema": table.schema, "table_name": table.name, "table_catalog": catalog}
                for table in sorted(tables, key=lambda table: table.name)
                if (table.schema == params["schema"] if "schema" in params else True)
                and table.schema != params.get("skip")
            ]
        elif template_id == "dbx.catalog":
            rows = [
                {
                    "table_schema": table.schema,
                    "table_name": table.name,
                    "column_name": column.name,
                    "full_data_type": column.full_data_type,
                    "is_nullable": "YES" if column.nullable else "NO",
                    "comment": column.comment,
                }
                for table in sorted(tables, key=lambda table: (table.schema, table.name))
                if (table.schema == params["schema"] if "schema" in params else True)
                and table.schema != params.get("skip")
                for column in table.columns
            ]
        else:
            rows = [
                {
                    "column_name": column.name,
                    "full_data_type": column.full_data_type,
                    "is_nullable": "YES" if column.nullable else "NO",
                }
                for table in tables
                if (table.schema, table.name) == (params["schema"], params["table"])
                for column in table.columns
            ]
        return picked, [tuple(row[name] for name in picked) for row in rows]

    def _table_named(self, node: Any) -> FakeTable:
        wanted = (node.catalog, node.db, node.name)
        for table in self._conn.workspace.tables:
            if (table.catalog, table.schema, table.name) == wanted:
                return table
        raise exc.ServerOperationError(
            f"[TABLE_OR_VIEW_NOT_FOUND] The table or view `{'`.`'.join(wanted)}` cannot be found.",
            {},
        )

    def _sample(self, text: str) -> pa.Table:
        tree = sqlglot.parse_one(text, read=DIALECT)
        table = self._table_named(tree.find(sqlglot.exp.Table))
        limit = int(tree.args["limit"].expression.name)
        return table.arrow([expression.name for expression in tree.expressions], limit)


def describe_json(table: FakeTable) -> str:
    """The ``json_metadata`` text of ``DESCRIBE TABLE EXTENDED ... AS JSON`` (doc-derived)."""
    return json.dumps(
        {
            "table_name": table.name,
            "catalog_name": table.catalog,
            "schema_name": table.schema,
            "namespace": [table.schema],
            "type": "MANAGED",
            "provider": "delta",
            "columns": [
                {"name": column.name, "type": column.type, "nullable": column.nullable}
                for column in table.columns
            ],
        }
    )


def template_of(text: str) -> str:
    """The gate template a statement of this shape belongs to."""
    tree = sqlglot.parse_one(text, read=DIALECT)
    if type(tree).__name__ == "Describe":
        return "dbx.describe_json"
    table = tree.find(sqlglot.exp.Table)
    if table is not None and table.db == "information_schema":
        markers = {node.name for node in tree.find_all(sqlglot.exp.Placeholder)}
        if table.name == "columns" and "table" not in markers:
            return "dbx.catalog"
        return {"tables": "dbx.tables", "columns": "dbx.columns"}[table.name]
    return "dbx.sample"


def _check_parameters(text: str, parameters: Any) -> None:
    """Named markers and the parameter mapping must name the same parameters."""
    tree = sqlglot.parse_one(text, read=DIALECT)
    markers = {node.name for node in tree.find_all(sqlglot.exp.Placeholder)}
    given = set(parameters) if isinstance(parameters, dict) else set()
    assert parameters is None or isinstance(parameters, dict), "named parameters only"
    assert markers == given, (markers, given)


# --- Spark ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FakeSparkTable:
    """One entry of ``spark.catalog.listTables``."""

    name: str
    catalog: str
    namespace: list[str]
    description: str | None = None
    tableType: str = "MANAGED"  # noqa: N815 - the real attribute name
    isTemporary: bool = False  # noqa: N815 - the real attribute name


class FakeStructType:
    """A Spark ``StructType``: ``jsonValue()`` gives the Spark JSON schema."""

    def __init__(self, columns: tuple[FakeColumn, ...]) -> None:
        self._columns = columns

    def jsonValue(self) -> dict[str, Any]:  # noqa: N802 - the real method name
        return {
            "type": "struct",
            "fields": [
                {"name": column.name, "type": column.spark, "nullable": column.nullable}
                | {"metadata": {} if column.comment is None else {"comment": column.comment}}
                for column in self._columns
            ],
        }


class FakeDataFrame:
    """A lazy DataFrame: nothing runs until ``toArrow()`` or ``toPandas()``."""

    def __init__(self, session: FakeSparkSession, table: FakeTable, names: list[str], limit: int):
        self._session = session
        self._table = table
        self._names = names
        self._limit = limit
        self.schema = FakeStructType(table.columns)

    def toArrow(self) -> pa.Table:  # noqa: N802 - the real method name
        self._session.collected.append("toArrow")
        return self._collect()

    def toPandas(self) -> Any:  # noqa: N802 - the real method name
        self._session.collected.append("toPandas")
        return self._collect().to_pandas()

    def _collect(self) -> pa.Table:
        session = self._session
        if session.stuck:
            deadline = time.monotonic() + 10
            while not session.interrupted:
                if time.monotonic() > deadline:
                    raise AssertionError("the stuck collect was never interrupted")
                time.sleep(0.01)
            raise RuntimeError("[OPERATION_CANCELED] Operation has been cancelled.")
        if session.collect_error is not None:
            raise session.collect_error
        return self._table.arrow(self._names, self._limit)


class FakeCatalog:
    """``spark.catalog``: ``listTables(dbName)`` over the fake tables."""

    def __init__(self, session: FakeSparkSession) -> None:
        self._session = session

    def listTables(  # noqa: N802 - the real method name
        self,
        dbName: str | None = None,
        pattern: str | None = None,  # noqa: N803
    ) -> list[FakeSparkTable]:
        session = self._session
        session.listed.append(dbName)
        assert pattern is None
        parts = [part.strip("`") for part in (dbName or "").split("`.`")]
        if len(parts) != 2:
            raise RuntimeError(f"[SCHEMA_NOT_FOUND] {dbName}")
        catalog, schema = parts
        tables = [
            FakeSparkTable(table.name, table.catalog, [table.schema])
            for table in session.tables
            if (table.catalog, table.schema) == (catalog, schema)
        ]
        return tables + session.temporary


class FakeSparkSession:
    """The active session of a notebook or job; records what the source asks of it."""

    def __init__(
        self,
        tables: list[FakeTable],
        *,
        arrow: bool = True,
        tags: bool = True,
        interrupt: bool = True,
    ) -> None:
        self.tables = tables
        self.catalog = FakeCatalog(self)
        self.listed: list[str | None] = []
        self.statements: list[str] = []
        self.opened: list[str] = []
        self.collected: list[str] = []
        self.temporary: list[FakeSparkTable] = []
        self.stuck = False
        self.collect_error: BaseException | None = None
        self.interrupted = False
        self.interrupts: list[str] = []
        self.tag_log: list[tuple[str, str]] = []
        if not arrow:
            self.no_arrow = True
        if tags:
            self.addTag = self._add_tag
            self.removeTag = self._remove_tag
            self.interruptTag = self._interrupt_tag
        if interrupt:
            self.interruptAll = self._interrupt_all

    def table(self, tableName: str) -> FakeDataFrame:  # noqa: N803
        self.opened.append(tableName)
        return FakeDataFrame(self, self._named(tableName), [], 0)

    def sql(self, sqlQuery: str, args: Any = None, **kwargs: Any) -> FakeDataFrame:  # noqa: N803
        assert args is None and not kwargs
        self.statements.append(sqlQuery)
        gate.check(gate.Statement("dbx.sample", DIALECT, sqlQuery))
        tree = sqlglot.parse_one(sqlQuery, read=DIALECT)
        node = tree.find(sqlglot.exp.Table)
        table = self._named(f"`{node.catalog}`.`{node.db}`.`{node.name}`")
        limit = int(tree.args["limit"].expression.name)
        frame = FakeDataFrame(self, table, [item.name for item in tree.expressions], limit)
        if getattr(self, "no_arrow", False):
            frame.toArrow = None  # type: ignore[method-assign,assignment]
        return frame

    def _named(self, name: str) -> FakeTable:
        parts = name.strip("`").split("`.`")
        for table in self.tables:
            if [table.catalog, table.schema, table.name] == parts:
                return table
        raise RuntimeError(f"[TABLE_OR_VIEW_NOT_FOUND] {name}")

    def _add_tag(self, tag: str) -> None:
        self.tag_log.append(("add", tag))

    def _remove_tag(self, tag: str) -> None:
        self.tag_log.append(("remove", tag))

    def _interrupt_tag(self, tag: str) -> list[str]:
        self.interrupts.append(f"tag:{tag}")
        self.interrupted = True
        return ["op-1"]

    def _interrupt_all(self) -> list[str]:
        self.interrupts.append("all")
        self.interrupted = True
        return ["op-1"]


def install_spark(monkeypatch: Any, session: FakeSparkSession | None) -> types.ModuleType:
    """Put a fake ``pyspark`` / ``pyspark.sql`` into ``sys.modules``; the active session is
    ``session`` (None: no active session)."""

    class SparkSession:
        @staticmethod
        def getActiveSession() -> FakeSparkSession | None:  # noqa: N802 - the real method name
            return session

    package = types.ModuleType("pyspark")
    module = types.ModuleType("pyspark.sql")
    module.SparkSession = SparkSession  # type: ignore[attr-defined]
    package.sql = module  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pyspark", package)
    monkeypatch.setitem(sys.modules, "pyspark.sql", module)
    return module


def block_spark(monkeypatch: Any) -> None:
    """Make ``import pyspark`` fail, as on a machine without it."""
    monkeypatch.setitem(sys.modules, "pyspark", None)
    monkeypatch.setitem(sys.modules, "pyspark.sql", None)


__all__ = [
    "DOC_COLUMNS",
    "FakeColumn",
    "FakeDatabricksConnection",
    "FakeDatabricksCursor",
    "FakeSparkSession",
    "FakeSparkTable",
    "FakeTable",
    "FakeWorkspace",
    "block_spark",
    "describe_json",
    "doc_rows",
    "install_spark",
    "max_retry_error",
    "template_of",
]
