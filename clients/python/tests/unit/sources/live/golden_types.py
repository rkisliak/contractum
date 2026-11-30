"""The frozen golden type tables: how each dialect's catalog types are compared.

A change to a row is a change to what ``contractum test`` reports for real tables: review it as
a behaviour change, never just to make a test pass.

Sources of the rows:

- postgres: verified locally against PostgreSQL 14 to 18 (``tests/live/test_postgres_types.py``
  checks the same types through a real catalog). Rows are keyed by the catalog parts the adapter
  reads: ``(typname, typcategory, typtype, atttypmod, element, typtypmod)``.
- tsql: the catalog ``DATA_TYPE`` word with its length, precision or scale, mapped through sqlglot
  and the T-SQL rules (``float`` is 64 bits, ``real`` 32, ``tinyint`` unsigned); the driver
  results quoted in the research were verified against SQL Server 2022 in Docker.
- snowflake: derived from the Snowflake documentation (type text from ``DESCRIBE TABLE`` and the
  ``SHOW COLUMNS`` ``data_type`` JSON); doc-derived until a real account exists.
- databricks: derived from the Databricks documentation (type text and the
  ``DESCRIBE TABLE ... AS JSON`` type objects); doc-derived until a real workspace exists.

``shown`` is the native type text a report shows for a JSON type object.
``arrow`` is the expected Arrow type (``pa.null()`` when the type is not comparable),
``read_as_text`` whether the adapter reads the values as text, ``note`` the field's note
(integer acceptance, an unbounded decimal, why a known type is not supported) and ``comparable``
whether checks on the column can run.
"""

from __future__ import annotations

from typing import NamedTuple

import pyarrow as pa


class Row(NamedTuple):
    native: str
    arrow: pa.DataType
    read_as_text: bool = False
    note: str | None = None
    comparable: bool = True
    shown: str | None = None
    """The native type a report shows when it differs from ``native`` (JSON type objects)."""


class PostgresRow(NamedTuple):
    catalog: tuple[str, str, str, int, str | None, int]
    native: str
    arrow: pa.DataType
    read_as_text: bool = False
    note: str | None = None
    comparable: bool = True


def _numeric(precision: int, scale: int) -> int:
    """The ``atttypmod`` PostgreSQL stores for ``numeric(precision, scale)``."""
    return (precision << 16 | scale) + 4


_UTC = pa.timestamp("us", tz="UTC")
_NAIVE = pa.timestamp("us")
_NULL = pa.null()
_UNBOUNDED = "numeric without scale accepts fractions"
_TOO_PRECISE = "precision 40 is above 38"

POSTGRES: list[PostgresRow] = [
    PostgresRow(("int2", "N", "b", -1, None, -1), "smallint", pa.int16()),
    PostgresRow(("int4", "N", "b", -1, None, -1), "integer", pa.int32()),
    PostgresRow(("int8", "N", "b", -1, None, -1), "bigint", pa.int64()),
    PostgresRow(("float4", "N", "b", -1, None, -1), "real", pa.float32()),
    PostgresRow(("float8", "N", "b", -1, None, -1), "double precision", pa.float64()),
    PostgresRow(
        ("numeric", "N", "b", _numeric(12, 2), None, -1), "numeric(12,2)", pa.decimal128(12, 2)
    ),
    PostgresRow(("numeric", "N", "b", _numeric(10, 0), None, -1), "numeric(10,0)", pa.int64()),
    PostgresRow(("numeric", "N", "b", _numeric(18, 0), None, -1), "numeric(18,0)", pa.int64()),
    PostgresRow(
        ("numeric", "N", "b", _numeric(30, 0), None, -1),
        "numeric(30,0)",
        pa.decimal128(30, 0),
        note="integer accepted as numeric(30,0)",
    ),
    PostgresRow(
        ("numeric", "N", "b", _numeric(38, 10), None, -1), "numeric(38,10)", pa.decimal128(38, 10)
    ),
    PostgresRow(
        ("numeric", "N", "b", _numeric(40, 5), None, -1),
        "numeric(40,5)",
        _NULL,
        note=_TOO_PRECISE,
        comparable=False,
    ),
    PostgresRow(("numeric", "N", "b", -1, None, -1), "numeric", pa.string(), True, note=_UNBOUNDED),
    PostgresRow(("varchar", "S", "b", 44, None, -1), "varchar(40)", pa.string()),
    PostgresRow(("varchar", "S", "b", -1, None, -1), "varchar", pa.string()),
    PostgresRow(("bpchar", "S", "b", 7, None, -1), "char(3)", pa.string()),
    PostgresRow(("text", "S", "b", -1, None, -1), "text", pa.string()),
    PostgresRow(("name", "S", "b", -1, None, -1), "name", pa.string()),
    PostgresRow(("bool", "B", "b", -1, None, -1), "boolean", pa.bool_()),
    PostgresRow(("date", "D", "b", -1, None, -1), "date", pa.date32()),
    PostgresRow(("time", "D", "b", -1, None, -1), "time", pa.time64("us")),
    PostgresRow(("timestamp", "D", "b", -1, None, -1), "timestamp", _NAIVE),
    PostgresRow(("timestamptz", "D", "b", 3, None, -1), "timestamptz(3)", _UTC),
    PostgresRow(("timestamptz", "D", "b", -1, None, -1), "timestamptz", _UTC),
    PostgresRow(("bytea", "U", "b", -1, None, -1), "bytea", pa.binary()),
    PostgresRow(("uuid", "U", "b", -1, None, -1), "uuid", pa.string(), True),
    PostgresRow(("json", "U", "b", -1, None, -1), "json", pa.string(), True),
    PostgresRow(("jsonb", "U", "b", -1, None, -1), "jsonb", pa.string(), True),
    PostgresRow(("inet", "I", "b", -1, None, -1), "inet", pa.string(), True),
    PostgresRow(("money", "N", "b", -1, None, -1), "money", pa.string(), True),
    PostgresRow(("interval", "T", "b", -1, None, -1), "interval", pa.string(), True),
    PostgresRow(("mood", "E", "e", -1, None, -1), "enum mood", pa.string(), True),
    PostgresRow(("_int4", "A", "b", -1, "int4", -1), "integer[]", pa.list_(pa.int32())),
    PostgresRow(("_text", "A", "b", -1, "text", -1), "text[]", pa.list_(pa.string())),
    PostgresRow(("_uuid", "A", "b", -1, "uuid", -1), "uuid[]", pa.list_(pa.string()), True),
    PostgresRow(
        ("_numeric", "A", "b", _numeric(10, 2), "numeric", -1),
        "numeric(10,2)[]",
        pa.list_(pa.decimal128(10, 2)),
    ),
    PostgresRow(
        ("positive", "N", "d", -1, "numeric", _numeric(10, 3)),
        "numeric(10,3)",
        pa.decimal128(10, 3),
    ),
    PostgresRow(("_numeric", "A", "b", -1, "numeric", -1), "numeric[]", _NULL, comparable=False),
    PostgresRow(
        ("numeric", "N", "b", (5 << 16 | 0x7FE) + 4, None, -1),
        "numeric(5,-2)",
        _NULL,
        comparable=False,
    ),
    PostgresRow(("_mood", "A", "b", -1, "mood", -1), "mood[]", _NULL, comparable=False),
    PostgresRow(("xml", "U", "b", -1, None, -1), "xml", _NULL, comparable=False),
    PostgresRow(("point", "G", "b", -1, None, -1), "point", _NULL, comparable=False),
    PostgresRow(("timetz", "D", "b", -1, None, -1), "timetz", _NULL, comparable=False),
    PostgresRow(("bit", "V", "b", 3, None, -1), "bit", _NULL, comparable=False),
    PostgresRow(("oid", "N", "b", -1, None, -1), "oid", _NULL, comparable=False),
    PostgresRow(("cidr", "I", "b", -1, None, -1), "cidr", _NULL, comparable=False),
    PostgresRow(("tsvector", "U", "b", -1, None, -1), "tsvector", _NULL, comparable=False),
    PostgresRow(("int4range", "R", "r", -1, None, -1), "int4range", _NULL, comparable=False),
    PostgresRow(("address", "C", "c", -1, None, -1), "address", _NULL, comparable=False),
]

TSQL: list[Row] = [
    Row("tinyint", pa.uint8()),
    Row("smallint", pa.int16()),
    Row("int", pa.int32()),
    Row("bigint", pa.int64()),
    Row("bit", pa.bool_()),
    Row("float", pa.float64()),
    Row("real", pa.float32()),
    Row("float(24)", pa.float32()),
    Row("float(53)", pa.float64()),
    Row("decimal(12,2)", pa.decimal128(12, 2)),
    Row("decimal(18,0)", pa.int64()),
    Row("decimal(38,0)", pa.decimal128(38, 0), note="integer accepted as decimal(38,0)"),
    Row("numeric(10,0)", pa.int64()),
    Row("money", pa.decimal128(19, 4)),
    Row("smallmoney", pa.decimal128(10, 4)),
    Row("char(10)", pa.string()),
    Row("varchar(10)", pa.string()),
    Row("nchar(10)", pa.string()),
    Row("nvarchar(10)", pa.string()),
    Row("varchar(max)", pa.string()),
    Row("nvarchar(max)", pa.string()),
    Row("text", pa.string()),
    Row("ntext", pa.string()),
    Row("uniqueidentifier", pa.string(), True),
    Row("binary(16)", pa.binary()),
    Row("varbinary(16)", pa.binary()),
    Row("varbinary(max)", pa.binary()),
    Row("image", pa.binary()),
    Row("rowversion", pa.binary()),
    Row("datetime2(7)", _NAIVE),
    Row("datetime", _NAIVE),
    Row("smalldatetime", _NAIVE),
    Row("datetimeoffset(7)", _UTC),
    Row("date", pa.date32()),
    Row("time(7)", pa.time64("us")),
    Row("xml", _NULL, comparable=False),
    Row("sql_variant", _NULL, comparable=False),
    Row("hierarchyid", _NULL, comparable=False),
    Row("geography", _NULL, comparable=False),
    Row("geometry", _NULL, comparable=False),
    Row("decimal(39,2)", _NULL, note="precision 39 is above 38", comparable=False),
]

SNOWFLAKE: list[Row] = [
    Row("NUMBER(38,0)", pa.decimal128(38, 0), note="integer accepted as NUMBER(38,0)"),
    Row("NUMBER(18,0)", pa.int64()),
    Row("NUMBER(10,2)", pa.decimal128(10, 2)),
    Row("VARCHAR(16777216)", pa.string()),
    Row("TEXT", pa.string()),
    Row("FLOAT", pa.float64()),
    Row("DOUBLE", pa.float64()),
    Row("BOOLEAN", pa.bool_()),
    Row("DATE", pa.date32()),
    Row("TIME(9)", pa.time64("us")),
    Row("TIMESTAMP_NTZ(9)", _NAIVE),
    Row("TIMESTAMP_LTZ(9)", _UTC),
    Row("TIMESTAMP_TZ(9)", _UTC),
    Row("BINARY(8388608)", pa.binary()),
    Row("VARIANT", _NULL, comparable=False),
    Row("OBJECT", _NULL, comparable=False),
    Row("ARRAY", _NULL, comparable=False),
    Row("GEOGRAPHY", _NULL, comparable=False),
    Row("GEOMETRY", _NULL, comparable=False),
    Row("VECTOR(FLOAT, 256)", _NULL, comparable=False),
    Row(
        '{"type":"FIXED","precision":38,"scale":0,"nullable":true}',
        pa.decimal128(38, 0),
        note="integer accepted as NUMBER(38,0)",
        shown="NUMBER(38,0)",
    ),
    Row(
        '{"type":"FIXED","precision":12,"scale":2,"nullable":true}',
        pa.decimal128(12, 2),
        shown="NUMBER(12,2)",
    ),
    Row(
        '{"type":"FIXED","precision":9,"scale":0,"nullable":false}', pa.int64(), shown="NUMBER(9,0)"
    ),
    Row(
        '{"type":"TEXT","length":16777216,"byteLength":16777216,"nullable":true,"fixed":false}',
        pa.string(),
        shown="TEXT",
    ),
    Row('{"type":"REAL","nullable":true}', pa.float64(), shown="REAL"),
    Row('{"type":"BOOLEAN","nullable":true}', pa.bool_(), shown="BOOLEAN"),
    Row('{"type":"DATE","nullable":true}', pa.date32(), shown="DATE"),
    Row('{"type":"TIME","precision":0,"scale":9,"nullable":true}', pa.time64("us"), shown="TIME"),
    Row(
        '{"type":"TIMESTAMP_NTZ","precision":0,"scale":9,"nullable":true}',
        _NAIVE,
        shown="TIMESTAMP_NTZ",
    ),
    Row(
        '{"type":"TIMESTAMP_LTZ","precision":0,"scale":9,"nullable":true}',
        _UTC,
        shown="TIMESTAMP_LTZ",
    ),
    Row(
        '{"type":"TIMESTAMP_TZ","precision":0,"scale":9,"nullable":true}',
        _UTC,
        shown="TIMESTAMP_TZ",
    ),
    Row(
        '{"type":"BINARY","length":8388608,"byteLength":8388608,"nullable":true}',
        pa.binary(),
        shown="BINARY",
    ),
    Row('{"type":"VARIANT","nullable":true}', _NULL, comparable=False, shown="VARIANT"),
    Row('{"type":"GEOGRAPHY","nullable":true}', _NULL, comparable=False, shown="GEOGRAPHY"),
    Row(
        '{"type":"FIXED","precision":38,"scale":0,"unknown":1}',
        _NULL,
        comparable=False,
        shown='{"type":"FIXED","precision":38,"scale":0,"unknown":1}',
    ),
]

DATABRICKS: list[Row] = [
    Row("decimal(10,2)", pa.decimal128(10, 2)),
    Row("decimal(10,0)", pa.int64()),
    Row("decimal(20,0)", pa.decimal128(20, 0), note="integer accepted as decimal(20,0)"),
    Row("string", pa.string()),
    Row("char(3)", pa.string()),
    Row("varchar(5)", pa.string()),
    Row("bigint", pa.int64()),
    Row("int", pa.int32()),
    Row("smallint", pa.int16()),
    Row("tinyint", pa.int8()),
    Row("boolean", pa.bool_()),
    Row("double", pa.float64()),
    Row("float", pa.float32()),
    Row("date", pa.date32()),
    Row("binary", pa.binary()),
    Row("timestamp", _UTC),
    Row("timestamp_ntz", _NAIVE),
    Row("array<string>", pa.list_(pa.string())),
    Row("map<string,int>", pa.map_(pa.string(), pa.int32())),
    Row("struct<a:int,b:string>", pa.struct([("a", pa.int32()), ("b", pa.string())])),
    Row(
        "array<struct<a:int,b:array<string>>>",
        pa.list_(pa.struct([("a", pa.int32()), ("b", pa.list_(pa.string()))])),
    ),
    Row("variant", _NULL, comparable=False),
    Row("interval day to second", _NULL, comparable=False),
    Row("interval year to month", _NULL, comparable=False),
    Row("void", _NULL, comparable=False),
    Row('{"name":"decimal","precision":10,"scale":2}', pa.decimal128(10, 2), shown="decimal(10,2)"),
    Row('{"name":"string","collation":"UTF8_BINARY"}', pa.string(), shown="string"),
    Row('{"name":"bigint"}', pa.int64(), shown="bigint"),
    Row('{"name":"timestamp_ltz"}', _UTC, shown="timestamp_ltz"),
    Row('{"name":"timestamp_ntz"}', _NAIVE, shown="timestamp_ntz"),
    Row(
        '{"name":"array","element_type":{"name":"int"},"element_nullable":false}',
        pa.list_(pa.field("element", pa.int32(), nullable=False)),
        shown="array<int>",
    ),
    Row(
        '{"name":"map","key_type":{"name":"string"},"value_type":{"name":"double"},'
        '"value_nullable":true}',
        pa.map_(pa.string(), pa.float64()),
        shown="map<string,double>",
    ),
    Row(
        '{"name":"struct","fields":[{"name":"a","type":{"name":"int"},"nullable":false},'
        '{"name":"b","type":{"name":"string"},"nullable":true,"comment":"text"}]}',
        pa.struct([pa.field("a", pa.int32(), nullable=False), pa.field("b", pa.string())]),
        shown="struct<a:int,b:string>",
    ),
    Row('{"name":"variant"}', _NULL, comparable=False, shown="variant"),
    Row(
        '{"name":"interval","start_unit":"day","end_unit":"second"}',
        _NULL,
        comparable=False,
        shown="interval",
    ),
    Row(
        '{"name":"decimal","precision":10,"scale":2,"unknown":1}',
        _NULL,
        comparable=False,
        shown="decimal",
    ),
]

GOLDEN: dict[str, list[Row]] = {"tsql": TSQL, "snowflake": SNOWFLAKE, "databricks": DATABRICKS}
"""The text-keyed tables; ``POSTGRES`` is keyed by catalog parts."""

UNMAPPED_REQUIRED: dict[str, frozenset[str]] = {
    "postgres": frozenset({"xml", "point"}),
    "tsql": frozenset({"sql_variant", "hierarchyid", "geography"}),
    "snowflake": frozenset({"VARIANT", "GEOGRAPHY", "VECTOR(FLOAT, 256)"}),
    "databricks": frozenset({"variant", "interval day to second"}),
}
"""Types every golden table must pin as not comparable (the plan's unmapped lists)."""
