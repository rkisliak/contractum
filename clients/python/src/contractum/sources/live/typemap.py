"""Catalog column types of live sources as Arrow types.

Only the type text is parsed, with ``sqlglot.parse_one(text, into=exp.DataType)`` in the source's
dialect: a column name never enters any SQL text here. The parsed type goes through the same
vendor type map as a contract's ``physicalType`` (``engine.types.vendor_to_arrow``), with arrays
mapped element by element. ``postgres_type_text`` builds the type text (``numeric(12,2)``,
``varchar(40)``, ``integer[]``) from the parts PostgreSQL's catalog stores.
"""

from __future__ import annotations

from typing import Any

import pyarrow as pa

from contractum.engine.types import vendor_to_arrow
from contractum.errors import DataLoadError, ExtraNotInstalledError

# sqlglot's FLOAT is the 32-bit type (PostgreSQL real) and its timestamps have no underscore,
# where the vendor type map follows the SQL spellings.
_SPELLINGS = {"FLOAT": "REAL", "TIMESTAMPNTZ": "TIMESTAMP_NTZ", "TIMESTAMPLTZ": "TIMESTAMP_LTZ"}

# PostgreSQL's internal type names (pg_type.typname) and their SQL spellings.
_PG_NAMES = {
    "int2": "smallint",
    "int4": "integer",
    "int8": "bigint",
    "float4": "real",
    "float8": "double precision",
    "bool": "boolean",
    "bpchar": "char",
}
_PG_LENGTH_TYPES = frozenset({"varchar", "bpchar"})
_PG_PRECISION_TYPES = frozenset({"timestamp", "timestamptz", "time", "timetz"})
_VARHDRSZ = 4
_PG_ARRAY = "A"
_PG_DOMAIN = "d"


def map_type(dialect: str, native: str, nullable: bool, *, name: str) -> pa.Field:
    """The Arrow field for column ``name`` of catalog type ``native`` in ``dialect``.

    Raises ``DataLoadError`` naming the column when the type has no Arrow mapping.
    """
    sqlglot, exp = _sqlglot()
    try:
        parsed = sqlglot.parse_one(native, into=exp.DataType, read=dialect)
    except (sqlglot.errors.SqlglotError, ValueError):
        parsed = None
    arrow = None if parsed is None else _arrow(exp, parsed)
    if arrow is None:
        raise DataLoadError(
            f"column {name!r} has the type {native} that has no Arrow mapping",
            hint="test a table or view whose columns have common SQL types",
        )
    return pa.field(name, arrow, nullable=nullable)


def postgres_type_text(
    typname: str,
    typcategory: str,
    typtype: str,
    atttypmod: int,
    element: str | None,
    typtypmod: int,
) -> str:
    """The SQL type text of a PostgreSQL column from its ``pg_attribute`` and ``pg_type`` parts.

    ``element`` is the element type of an array or the base type of a domain; ``atttypmod`` is
    the column's type modifier and ``typtypmod`` the domain's.
    """
    if typcategory == _PG_ARRAY and element is not None:
        return _pg_named(element, atttypmod) + "[]"
    if typtype == _PG_DOMAIN and element is not None:
        return _pg_named(element, typtypmod)
    return _pg_named(typname, atttypmod)


def _pg_named(typname: str, typmod: int) -> str:
    spelled = _PG_NAMES.get(typname, typname)
    if typname == "numeric" and typmod >= _VARHDRSZ:
        packed = typmod - _VARHDRSZ
        scale = packed & 0x7FF
        if scale & 0x400:
            scale -= 0x800
        return f"numeric({(packed >> 16) & 0xFFFF},{scale})"
    if typname in _PG_LENGTH_TYPES and typmod >= _VARHDRSZ:
        return f"{spelled}({typmod - _VARHDRSZ})"
    if typname in _PG_PRECISION_TYPES and typmod >= 0:
        return f"{spelled}({typmod})"
    return spelled


def _arrow(exp: Any, parsed: Any) -> pa.DataType | None:
    if parsed.this == exp.DataType.Type.ARRAY:
        items = parsed.expressions
        element = _arrow(exp, items[0]) if len(items) == 1 else None
        return None if element is None else pa.list_(element)
    text: str = parsed.sql()
    head, bracket, rest = text.partition("(")
    return vendor_to_arrow(_SPELLINGS.get(head, head) + bracket + rest)


def _sqlglot() -> tuple[Any, Any]:
    try:
        import sqlglot
        from sqlglot import exp
    except ImportError:
        raise ExtraNotInstalledError("postgres", "reading a live table's column types") from None
    return sqlglot, exp


__all__ = ["map_type", "postgres_type_text"]
