"""A Databricks table read through the Spark session of the runtime the code runs in.

``databricks:///CATALOG/SCHEMA`` (a source without a workspace host) means the active Spark
session of the Databricks notebook or job that runs the code. It needs no credentials: the session
reads with the Unity Catalog rights of whoever runs the notebook or job. pyspark is never a
dependency of the SDK; it is imported only here, and only for such a source.

``in_databricks_runtime()`` is true when ``DATABRICKS_RUNTIME_VERSION`` is set (Databricks sets it
on its clusters) or, where that variable is missing (it may be on serverless compute), when pyspark
imports and has an active session.

``SparkSource`` is a ``SqlSource`` over ``SparkAdapter``, so names resolve, samples are bounded and
errors are cleaned exactly as for the SQL connector. Tables are listed with
``spark.catalog.listTables`` (the catalog API, no SQL text) and matched by the client; columns come
from ``spark.table(name).schema`` with each column's nullability; the sample is the gate-checked
``SELECT ... LIMIT n+1`` statement of the SQL connector, run with ``spark.sql`` through
``SparkCursor`` (the only way this module runs SQL) and collected with ``toArrow()`` (pandas'
``toPandas()`` on runtimes without it). Rows and bytes are checked after the collect, which the
``LIMIT`` already bounds. At the deadline the source interrupts its own operation by tag
(``interruptTag``) where the session supports tags, otherwise every operation of the session
(``interruptAll``); a session with neither cannot be interrupted, and the read then ends when the
collect returns. These behaviours follow the Spark documentation; they are tested against a
faithful fake of a session, not a live workspace.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import uuid
from collections.abc import Iterator, Sequence
from typing import Any

import pyarrow as pa

from contractum.errors import SourceError, UsageError
from contractum.sources.live import SourceDescriptor, TableRef, gate, typemap
from contractum.sources.live.catalog import CatalogColumn
from contractum.sources.live.limits import MAX_TIMEOUT
from contractum.sources.live.redact import Redactor
from contractum.sources.live.spec import SourceSpec
from contractum.sources.live.sqlbase import (
    CatalogRow,
    ConnectFailure,
    SqlAdapter,
    SqlSource,
    cast_to_schema,
)

RUNTIME_VARIABLE = "DATABRICKS_RUNTIME_VERSION"
DIALECT = "databricks"
DEFAULT_SCHEMA = "default"
AUTH = "spark-session"
TLS = "in-runtime session"
_CANCEL_WORDS = ("operation_canceled", "cancelled", "canceled", "interrupted")
# Spark's JSON names of the integer types, as the Databricks catalog spells them.
_SPARK_NAMES = {"byte": "tinyint", "short": "smallint", "integer": "int", "long": "bigint"}
_DECIMAL = re.compile(r"decimal\(\s*(\d+)\s*,\s*(\d+)\s*\)")
_LENGTH = re.compile(r"(char|varchar)\(\s*(\d+)\s*\)")
_COLLATED = re.compile(r"string collate (\S+)")
_MAX_DEPTH = typemap.MAX_DEPTH


class _Cancelled(Exception):
    """The client deadline interrupted the running operation."""


def in_databricks_runtime() -> bool:
    """Whether the code runs inside a Databricks runtime (cluster, job or serverless)."""
    if os.environ.get(RUNTIME_VARIABLE):
        return True
    return _active_session() is not None


def _active_session() -> Any:
    """The active Spark session, or None (also when pyspark is not installed)."""
    try:
        from pyspark.sql import SparkSession
    except ImportError:
        return None
    return SparkSession.getActiveSession()


def open_spark(spec: SourceSpec) -> SparkSource:
    """The source of ``databricks:///CATALOG/SCHEMA``; refused outside a Databricks runtime."""
    if not in_databricks_runtime():
        raise UsageError(
            "a Databricks source without a host means the Spark session of the Databricks "
            "notebook or job this code runs in, and this is not a Databricks runtime",
            hint="outside Databricks, give the workspace host: "
            "databricks://HOST/CATALOG/SCHEMA?http_path=...",
        )
    return SparkSource(spec)


class SparkCursor:
    """An ``execute`` that runs ``spark.sql``; only ``gate.execute_readonly`` calls it."""

    def __init__(self, spark: Any) -> None:
        self._spark = spark
        self.dataframe: Any = None

    def execute(self, query: str, params: object = None) -> None:
        if params is not None:
            raise SourceError("refused-statement", "refused statement: Spark takes no parameters")
        self.dataframe = self._spark.sql(query)


class SparkAdapter(SqlAdapter):
    """The Spark side of a ``SqlSource``: the active session, its catalog and the sample."""

    label = "Spark"
    missing_table_hint = (
        "pass --table SCHEMA.TABLE; the session lists only the tables you may see, so you need "
        "USE CATALOG, USE SCHEMA and SELECT"
    )

    def __init__(self, spec: SourceSpec) -> None:
        catalog = spec.catalog
        if catalog is None:
            raise UsageError("a Databricks source needs a catalog")
        self._spec = spec
        self._catalog = catalog
        self.redactor = Redactor()
        self.user: str | None = "active session"
        self.default_schema = spec.schema or DEFAULT_SCHEMA
        self.statement_timeout = MAX_TIMEOUT
        self.descriptor = SourceDescriptor(
            kind="databricks",
            host="",
            port=None,
            database=catalog,
            schema=spec.schema,
            auth=AUTH,
            tls=TLS,
            columns_from="Spark table schema",
        )
        self._spark: Any = None
        self._lock = threading.Lock()
        self._tag: str | None = None
        self._running = False
        self._cancelled = False
        self._listings: dict[str, list[CatalogRow]] = {}

    def __repr__(self) -> str:
        return f"SparkAdapter({self._catalog!r})"

    def connect(self) -> None:
        session = _active_session()
        if session is None:
            raise SourceError(
                "connect",
                "no active Spark session: a Databricks source without a host reads through the "
                "Spark session of the Databricks notebook or job this code runs in",
                hint="run it in a Databricks notebook or job, or give the workspace host",
            )
        self._spark = session

    def notice_before_sample(self) -> str | None:
        # The session's compute is already running for the notebook or job.
        return None

    def limit_statements(self, seconds: int) -> None:
        with self._lock:
            self._cancelled = False

    def classify_connect_error(self, exc: Exception) -> ConnectFailure:
        return "connect"

    def is_cancelled(self, exc: Exception) -> bool:
        if isinstance(exc, _Cancelled) or self._cancelled:
            return True
        text = str(exc).lower()
        return any(word in text for word in _CANCEL_WORDS)

    def sign_in_hint(self) -> str:
        return "the session reads with the Unity Catalog rights of the notebook or job"

    def resolve_rows(self, schema: str | None, table: str) -> list[CatalogRow]:
        return [row for row in self._listing(schema) if row[1] == table]

    def name_rows(self, schema: str | None) -> list[CatalogRow]:
        return self._listing(schema)

    def table_rows(self, schema: str) -> list[str]:
        return sorted(row[1] for row in self._listing(schema))

    def columns(self, ref: TableRef, handle: object) -> pa.Schema:
        document = self._session().table(qualified(self._catalog, *ref.parts)).schema.jsonValue()
        fields = document.get("fields") if isinstance(document, dict) else None
        if not isinstance(fields, list) or not fields:
            raise SourceError(
                "read-access",
                f"the session cannot read the columns of {ref.display}",
                hint="you need SELECT on the table",
            )
        return pa.schema([_field(item) for item in fields])

    def catalog_columns(self, schema: str | None) -> list[CatalogColumn]:
        """The columns of every table of ``schema`` (the source's schema when not given) from
        the session's catalog: each table's schema fields with their ``comment`` metadata. No SQL
        text is sent and no table row is read."""
        if schema is None and self._spec.schema is None:
            raise UsageError(
                "name the schema to export",
                hint="pass --schema NAME or use databricks:///CATALOG/SCHEMA",
            )
        spark = self._session()
        columns: list[CatalogColumn] = []
        for table_schema, table, _ in sorted(self._listing(schema)):
            document = spark.table(qualified(self._catalog, table_schema, table)).schema.jsonValue()
            fields = document.get("fields") if isinstance(document, dict) else None
            for item in fields if isinstance(fields, list) else ():
                columns.append(_catalog_column(table_schema, table, item))
        return columns

    def sample(self, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> Iterator[pa.Table]:
        """The first ``rows`` rows of ``fields``, collected once and cast to the catalog types."""
        from contractum.sources.live.databricks import sample_text

        spark = self._session()
        statement = gate.Statement(
            "dbx.sample", DIALECT, sample_text(self._catalog, ref, fields, rows)
        )
        schema = pa.schema(fields)
        cursor = SparkCursor(spark)
        self._begin(spark)
        try:
            gate.execute_readonly(cursor, statement)
            table = _collect(cursor.dataframe)
            if self._cancelled:
                raise _Cancelled("the read was interrupted")
        finally:
            self._end(spark)
        yield cast_to_schema(table, schema)

    def cancel(self) -> None:
        """Interrupt the running collect; called from the watchdog thread."""
        with self._lock:
            self._cancelled = True
            spark, tag, running = self._spark, self._tag, self._running
        if spark is None or not running:
            return
        if tag is not None and callable(getattr(spark, "interruptTag", None)):
            spark.interruptTag(tag)
        elif callable(getattr(spark, "interruptAll", None)):
            spark.interruptAll()

    def close(self) -> None:
        # The session belongs to the notebook or job: it is never stopped here.
        self._spark = None

    def _session(self) -> Any:
        if self._spark is None:
            raise UsageError("the Spark session is not open")
        return self._spark

    def _listing(self, schema: str | None) -> list[CatalogRow]:
        wanted = schema if schema is not None else self._spec.schema
        if wanted is None:
            raise UsageError(
                "name the schema of the table",
                hint="use databricks:///CATALOG/SCHEMA or pass --table SCHEMA.TABLE",
            )
        cached = self._listings.get(wanted)
        if cached is not None:
            return cached
        tables = self._session().catalog.listTables(qualified(self._catalog, wanted))
        listing: list[CatalogRow] = [
            (_schema_of(table, wanted), str(table.name), None)
            for table in tables
            if not getattr(table, "isTemporary", False)
        ]
        self._listings[wanted] = listing
        return listing

    def _begin(self, spark: Any) -> None:
        tag: str | None = None
        if all(callable(getattr(spark, name, None)) for name in ("addTag", "removeTag")):
            tag = f"contractum-{uuid.uuid4().hex}"
            spark.addTag(tag)
        with self._lock:
            self._tag, self._running = tag, True

    def _end(self, spark: Any) -> None:
        with self._lock:
            tag, self._tag, self._running = self._tag, None, False
        if tag is not None:
            with contextlib.suppress(Exception):
                spark.removeTag(tag)


class SparkSource(SqlSource):
    """A read-only view of one Databricks catalog through the active Spark session."""

    def __init__(self, spec: SourceSpec) -> None:
        super().__init__(SparkAdapter(spec))


def qualified(*parts: str) -> str:
    """``parts`` as one Spark multi-part name, each part in backticks (a backtick doubled)."""
    return ".".join("`" + part.replace("`", "``") + "`" for part in parts)


def spark_mapping(spark_type: object) -> typemap.TypeMapping:
    """How a column of Spark JSON type ``spark_type`` is compared (through the Databricks map).

    A plain type (``"long"``, ``"decimal(12,2)"``) is mapped from its Databricks spelling; an
    array, map or struct is turned into the ``DESCRIBE ... AS JSON`` type object first, so the
    nullability of elements, values and fields is kept.
    """
    if isinstance(spark_type, str):
        return typemap.mapping(DIALECT, _plain_text(spark_type))
    return typemap.mapping(DIALECT, json.dumps(_type_object(spark_type, 0)))


def _field(item: object) -> pa.Field:
    if not isinstance(item, dict) or not isinstance(item.get("name"), str):
        raise SourceError("read-access", "the Spark table schema has a field without a name")
    nullable = item.get("nullable", True)
    return spark_mapping(item.get("type")).field(
        item["name"], nullable if isinstance(nullable, bool) else True, DIALECT
    )


def _catalog_column(schema: str, table: str, item: object) -> CatalogColumn:
    """One Spark schema field as a catalog column: its type text and its ``comment`` metadata."""
    field = _field(item)  # refuses a field without a name
    document: dict[str, Any] = item if isinstance(item, dict) else {}
    metadata = document.get("metadata")
    comment = metadata.get("comment") if isinstance(metadata, dict) else None
    text = spark_mapping(document.get("type")).native
    return CatalogColumn(
        schema,
        table,
        field.name,
        text,
        field.nullable,
        comment if isinstance(comment, str) and comment else None,
    )


def _plain_text(text: str) -> str:
    lowered = text.strip().lower()
    return _SPARK_NAMES.get(lowered, lowered)


def _type_object(value: object, depth: int) -> dict[str, Any]:
    """The ``DESCRIBE ... AS JSON`` type object of a Spark JSON type (unknown types are kept by
    name, which the Databricks map reports as not comparable)."""
    if depth > _MAX_DEPTH:
        return {"name": "unknown"}
    if isinstance(value, str):
        return _text_type_object(_plain_text(value))
    if not isinstance(value, dict):
        return {"name": "unknown"}
    kind = value.get("type")
    if kind == "array":
        return {
            "name": "array",
            "element_type": _type_object(value.get("elementType"), depth + 1),
            "element_nullable": value.get("containsNull", True),
        }
    if kind == "map":
        return {
            "name": "map",
            "key_type": _type_object(value.get("keyType"), depth + 1),
            "value_type": _type_object(value.get("valueType"), depth + 1),
            "value_nullable": value.get("valueContainsNull", True),
        }
    if kind == "struct" and isinstance(value.get("fields"), list):
        return {
            "name": "struct",
            "fields": [_field_object(item, depth) for item in value["fields"]],
        }
    return {"name": "unknown"}


def _text_type_object(text: str) -> dict[str, Any]:
    """The type object of a type Spark writes as one string."""
    decimal = _DECIMAL.fullmatch(text)
    if decimal is not None:
        return {"name": "decimal", "precision": int(decimal[1]), "scale": int(decimal[2])}
    length = _LENGTH.fullmatch(text)
    if length is not None:
        return {"name": length[1], "length": int(length[2])}
    collated = _COLLATED.fullmatch(text)
    if collated is not None:
        return {"name": "string", "collation": collated[1]}
    return {"name": text}


def _field_object(item: object, depth: int) -> dict[str, Any]:
    """One struct field; something that is not an object has no name, type or nullability."""
    if not isinstance(item, dict):
        return {"name": None, "type": _type_object(None, depth + 1), "nullable": None}
    return {
        "name": item.get("name"),
        "type": _type_object(item.get("type"), depth + 1),
        "nullable": item.get("nullable", True),
    }


def _schema_of(table: Any, wanted: str) -> str:
    namespace = getattr(table, "namespace", None)
    if isinstance(namespace, (list, tuple)) and namespace and isinstance(namespace[-1], str):
        return namespace[-1]
    return wanted


def _collect(frame: Any) -> pa.Table:
    """The rows of ``frame`` as Arrow: ``toArrow()`` where it exists, else through pandas."""
    to_arrow = getattr(frame, "toArrow", None)
    if callable(to_arrow):
        table: pa.Table = to_arrow()
        return table
    return pa.Table.from_pandas(frame.toPandas(), preserve_index=False)


__all__ = [
    "RUNTIME_VARIABLE",
    "SparkAdapter",
    "SparkCursor",
    "SparkSource",
    "in_databricks_runtime",
    "open_spark",
    "qualified",
    "spark_mapping",
]
