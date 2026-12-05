"""Catalog column types of live sources as Arrow types, one frozen map per dialect.

The input is the catalog's own type text (``numeric(12,2)``, ``nvarchar(max)``, ``NUMBER(38,0)``,
``array<struct<a:int>>``) or a catalog JSON type object (Snowflake ``SHOW COLUMNS``, Databricks
``DESCRIBE ... AS JSON``), never a driver type object. Only the type text is parsed, with
``sqlglot.parse_one(text, into=exp.DataType)`` in the source's dialect: a column name never enters
any SQL text here. Per-dialect rules run before the generic leaf map of ``engine.types``; arrays,
maps and structs are mapped element by element. JSON is read with strict ``json.loads`` and a key
allow-list per dialect. The golden tables in ``tests/unit/sources/live/golden_types.py`` pin every
row.

``map_type`` never raises for any type text: a type with no Arrow mapping becomes a ``pa.null()``
field whose metadata names the native type (``NATIVE_TYPE_KEY``), and the engine reports every
check on it as skipped ("type not comparable"), never passed or failed. Decimals follow one rule
for every dialect: precision above 38 (or a negative scale, or a scale above the precision) is not
comparable, a scale-0 decimal of at most 18 digits is ``int64``, a larger scale-0 decimal stays
``decimal128(p, 0)`` and is marked integer-compatible (``INTEGER_COMPATIBLE_KEY``), and PostgreSQL
``numeric`` without precision is read as text and settled into an exact decimal per sample
(``UNBOUNDED_DECIMAL_KEY``, ``settle_decimals``), never a float. PostgreSQL types the driver hands
over as Python objects (uuid, json, jsonb, inet, money, interval, enums) are string columns read
as text client-side (``READ_AS_TEXT_KEY``).

The metadata keys are repeated as literals in ``engine.arrow_backend``, which may not import this
module; a unit test keeps both in step. Native type text is untrusted catalog output: it is
shortened here and reaches reports only through the sanitising report writers.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any, cast

import pyarrow as pa

from contractum.engine.types import vendor_to_arrow
from contractum.errors import DataLoadError, ExtraNotInstalledError

NATIVE_TYPE_KEY = b"contractum.native_type"
"""Set on a field whose type is not comparable: the native type text (shortened)."""
DIALECT_KEY = b"contractum.dialect"
"""Set next to ``NATIVE_TYPE_KEY``: the dialect the native type belongs to."""
UNSUPPORTED_KEY = b"contractum.unsupported"
"""Set next to ``NATIVE_TYPE_KEY`` when a known type is out of range: why it is not supported."""
INTEGER_COMPATIBLE_KEY = b"contractum.integer_compatible"
"""Set on a scale-0 decimal wider than 18 digits: a contract integer accepts it, with a note."""
UNBOUNDED_DECIMAL_KEY = b"contractum.unbounded_decimal"
"""Set on PostgreSQL ``numeric`` without precision: an exact decimal of unknown scale."""
READ_AS_TEXT_KEY = b"contractum.read_as_text"
"""For the adapter: convert the values to text (``text``) or to sorted JSON text (``json``)."""

MAX_DECIMAL_PRECISION = 38
MAX_INT64_PRECISION = 18
UNBOUNDED_NOTE = "numeric without scale accepts fractions"
# Longest type text or JSON object that is parsed at all, the deepest nesting that is mapped, and
# the longest native type text a field carries into a report.
MAX_TYPE_TEXT = 8192
MAX_DEPTH = 32
MAX_SHOWN = 120

# The precision and scale a dialect gives a decimal written without them (PostgreSQL has none).
_DECIMAL_DEFAULTS = {"tsql": (18, 0), "databricks": (10, 0), "snowflake": (38, 0)}
_TEXT = b"text"
_JSON = b"json"


@dataclass(frozen=True)
class TypeMapping:
    """How one catalog type is compared.

    ``arrow`` is the column's Arrow type (``pa.null()`` when not ``comparable``), ``native`` the
    shortened native type text, ``read_as_text`` asks the adapter for text values (``json_text``:
    sorted JSON text), ``note`` explains a special case (integer acceptance, an unbounded
    decimal, why a known type is not supported), ``nullable`` is the catalog JSON's own nullable
    flag when it has one.
    """

    arrow: pa.DataType
    native: str
    read_as_text: bool = False
    note: str | None = None
    comparable: bool = True
    integer_compatible: bool = False
    unbounded_decimal: bool = False
    json_text: bool = False
    nullable: bool | None = None

    def field(self, name: str, nullable: bool, dialect: str) -> pa.Field:
        """The Arrow field of column ``name``, with the metadata the engine and adapter read."""
        metadata: dict[bytes, bytes] = {}
        if not self.comparable:
            metadata[NATIVE_TYPE_KEY] = self.native.encode()
            metadata[DIALECT_KEY] = dialect.encode()
            if self.note is not None:
                metadata[UNSUPPORTED_KEY] = self.note.encode()
        if self.integer_compatible:
            metadata[INTEGER_COMPATIBLE_KEY] = self.native.encode()
        if self.unbounded_decimal:
            metadata[UNBOUNDED_DECIMAL_KEY] = self.native.encode()
        if self.read_as_text:
            metadata[READ_AS_TEXT_KEY] = _JSON if self.json_text else _TEXT
        own = nullable if self.nullable is None else self.nullable
        if pa.types.is_null(self.arrow):
            own = True  # Arrow has no non-nullable null field
        return pa.field(name, self.arrow, nullable=own, metadata=metadata or None)


def map_type(dialect: str, native: str, nullable: bool, *, name: str) -> pa.Field:
    """The Arrow field for column ``name`` of catalog type ``native`` in ``dialect``.

    Never raises for any type text: a type with no mapping gives a ``pa.null()`` field that
    names the native type in its metadata. Raises ``ExtraNotInstalledError`` without sqlglot.
    """
    return mapping(dialect, native).field(name, nullable, dialect)


def mapping(dialect: str, native: str) -> TypeMapping:
    """How a catalog type text or JSON type object of ``dialect`` is compared."""
    text = native.strip()
    if len(text) > MAX_TYPE_TEXT:
        return _unmapped(text)
    if text.startswith("{"):
        return _json_mapping(dialect, text)
    return _text_mapping(dialect, text)


def readable(field: pa.Field) -> bool:
    """Whether the adapter reads the values of ``field`` (an uncomparable column is not read)."""
    return NATIVE_TYPE_KEY not in (field.metadata or {})


def read_as_text(field: pa.Field) -> str | None:
    """``text`` or ``json`` when the adapter must turn the values of ``field`` into text."""
    value = (field.metadata or {}).get(READ_AS_TEXT_KEY)
    return None if value is None else value.decode()


# --- PostgreSQL catalog parts -------------------------------------------------------------------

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
_PG_ENUM = "e"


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
    the column's type modifier and ``typtypmod`` the domain's. An enum is its type name.
    """
    if typcategory == _PG_ARRAY and element is not None:
        return _pg_named(element, atttypmod) + "[]"
    if typtype == _PG_DOMAIN and element is not None:
        return _pg_named(element, typtypmod)
    return _pg_named(typname, atttypmod)


def postgres_mapping(
    typname: str,
    typcategory: str,
    typtype: str,
    atttypmod: int,
    element: str | None,
    typtypmod: int,
) -> TypeMapping:
    """How a PostgreSQL column is compared, from its catalog parts (an enum is read as text)."""
    text = postgres_type_text(typname, typcategory, typtype, atttypmod, element, typtypmod)
    if typtype == _PG_ENUM:
        return TypeMapping(pa.string(), _shown(f"enum {text}"), read_as_text=True)
    return mapping("postgres", text)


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


# --- decimals -----------------------------------------------------------------------------------


def _decimal(dialect: str, precision: int | None, scale: int | None, shown: str) -> TypeMapping:
    """The decimal rule shared by every dialect (see the module docstring)."""
    if precision is None:
        if dialect == "postgres":
            return TypeMapping(
                pa.string(),
                shown,
                read_as_text=True,
                note=UNBOUNDED_NOTE,
                unbounded_decimal=True,
            )
        precision, scale = _DECIMAL_DEFAULTS.get(dialect, (MAX_DECIMAL_PRECISION, 0))
    scale = 0 if scale is None else scale
    if precision > MAX_DECIMAL_PRECISION:
        return _unsupported(shown, f"precision {precision} is above {MAX_DECIMAL_PRECISION}")
    if precision < 1:
        return _unsupported(shown, f"precision {precision} is below 1")
    if scale < 0:
        return _unsupported(shown, "a negative scale is not supported")
    if scale > precision:
        return _unsupported(shown, "a scale above the precision is not supported")
    if scale == 0 and precision <= MAX_INT64_PRECISION:
        return TypeMapping(pa.int64(), shown)
    if scale == 0:
        return TypeMapping(
            pa.decimal128(precision, 0),
            shown,
            note=f"integer accepted as {shown}",
            integer_compatible=True,
        )
    return TypeMapping(pa.decimal128(precision, scale), shown)


def settle_decimals(table: pa.Table) -> pa.Table:
    """``table`` with each unbounded-decimal text column as the exact decimal its values need.

    The precision and scale come from the values read (at least ``decimal128(1, 0)``). Values
    that need more than 38 digits make the column not comparable (its values are dropped, never
    rounded); NaN or infinity raise ``DataLoadError`` naming the column.
    """
    for position, field in enumerate(table.schema):
        if UNBOUNDED_DECIMAL_KEY not in (field.metadata or {}):
            continue
        settled_field, values = _settled(field, table.column(position).to_pylist())
        table = table.set_column(position, settled_field, values)
    return table


def _settled(field: pa.Field, texts: list[Any]) -> tuple[pa.Field, pa.Array]:
    numbers = [None if text is None else _exact(field.name, text) for text in texts]
    whole = scale = 0
    for number in numbers:
        if number is None:
            continue
        _, digits, sign_or_exponent = number.as_tuple()
        exponent = cast(int, sign_or_exponent)  # finite: _exact refused NaN and infinity
        scale = max(scale, -exponent)
        whole = max(whole, len(digits) + exponent)
    precision = max(whole + scale, scale, 1)
    native = (field.metadata or {})[UNBOUNDED_DECIMAL_KEY].decode()
    if precision > MAX_DECIMAL_PRECISION:
        unsupported = _unsupported(native, f"values need more than {MAX_DECIMAL_PRECISION} digits")
        dialect = (field.metadata or {}).get(DIALECT_KEY, b"postgres").decode()
        return unsupported.field(field.name, field.nullable, dialect), pa.nulls(len(numbers))
    arrow = pa.decimal128(precision, scale)
    return field.with_type(arrow), pa.array(numbers, type=arrow)


def _exact(name: str, text: object) -> Decimal:
    try:
        number = Decimal(str(text))
    except InvalidOperation:
        number = Decimal("NaN")
    if not number.is_finite():
        raise DataLoadError(
            f"column {name!r} holds a value that is not a finite number (NaN or infinity)",
            hint="an exact decimal cannot hold NaN or infinity; test a view that filters them",
        )
    return number


# --- type text ----------------------------------------------------------------------------------


def _text_mapping(dialect: str, text: str) -> TypeMapping:
    shown = _shown(text)
    if dialect == "tsql":
        tsql = _tsql_float(text, shown)
        if tsql is not None:
            return tsql
    sqlglot, exp = _sqlglot()
    try:
        parsed = sqlglot.parse_one(text, into=exp.DataType, read=dialect)
    except Exception:  # noqa: BLE001 - untrusted catalog text: any parser failure means unmapped
        return _unmapped(text)
    try:
        return _tree(dialect, exp, parsed, shown, 0)
    except RecursionError:
        return _unmapped(text)


def _tsql_float(text: str, shown: str) -> TypeMapping | None:
    """T-SQL ``float`` is 64 bits (``float(n)``: 32 bits up to n = 24) and ``real`` 32 bits.

    Read from the catalog's type word before sqlglot, which spells both as its 32-bit FLOAT.
    """
    word, _, rest = text.partition("(")
    word = word.strip().lower()
    if word == "real" and not rest:
        return TypeMapping(pa.float32(), shown)
    if word != "float":
        return None
    if not rest:
        return TypeMapping(pa.float64(), shown)
    digits = rest.rstrip(")").strip()
    if not (rest.endswith(")") and digits.isascii() and digits.isdigit()):
        return _unmapped(text)
    bits = int(digits)
    if not 1 <= bits <= 53:
        return _unmapped(text)
    return TypeMapping(pa.float32() if bits <= 24 else pa.float64(), shown)


def _array_tree(dialect: str, exp: Any, node: Any, shown: str, depth: int) -> TypeMapping:
    items = node.expressions
    if len(items) != 1:
        return _unmapped(shown)
    return _list(_tree(dialect, exp, items[0], shown, depth + 1), shown)


def _map_tree(dialect: str, exp: Any, node: Any, shown: str, depth: int) -> TypeMapping:
    items = node.expressions
    if len(items) != 2:
        return _unmapped(shown)
    key = _tree(dialect, exp, items[0], shown, depth + 1)
    value = _tree(dialect, exp, items[1], shown, depth + 1)
    return _map(key, value, True, shown)


def _struct_tree(dialect: str, exp: Any, node: Any, shown: str, depth: int) -> TypeMapping:
    children: list[tuple[str, TypeMapping, bool]] = []
    for column in node.expressions:
        if not isinstance(column, exp.ColumnDef) or column.args.get("kind") is None:
            return _unmapped(shown)
        child = _tree(dialect, exp, column.args["kind"], shown, depth + 1)
        children.append((column.name, child, True))
    return _struct(children, shown)


def _decimal_tree(dialect: str, exp: Any, node: Any, shown: str) -> TypeMapping:
    arguments = _arguments(exp, node)
    if arguments is None or len(arguments) > 2:
        return _unmapped(shown)
    precision = arguments[0] if arguments else None
    scale = arguments[1] if len(arguments) == 2 else None
    return _decimal(dialect, precision, scale, shown)


def _tree(dialect: str, exp: Any, node: Any, shown: str, depth: int) -> TypeMapping:
    """The mapping of one parsed sqlglot ``DataType`` (recursive for nested types)."""
    if depth > MAX_DEPTH or not isinstance(node, exp.DataType):
        return _unmapped(shown)
    kinds = exp.DataType.Type
    kind = node.this
    if kind == kinds.ARRAY:
        return _array_tree(dialect, exp, node, shown, depth)
    if kind == kinds.MAP:
        return _map_tree(dialect, exp, node, shown, depth)
    if kind == kinds.STRUCT:
        return _struct_tree(dialect, exp, node, shown, depth)
    if kind == kinds.DECIMAL:
        return _decimal_tree(dialect, exp, node, shown)
    kind_name = str(getattr(kind, "name", kind))
    leaf = _LEAVES.get((dialect, kind_name)) or _LEAVES.get(("", kind_name))
    if leaf is not None:
        return leaf(shown)
    if _arguments(exp, node) is None and not _max_length(exp, node):
        # A parameter that is neither a plain number nor MAX (string and binary lengths).
        return _unmapped(shown)
    head = node.sql().partition("(")[0].strip()
    arrow = vendor_to_arrow(head)
    return _unmapped(shown) if arrow is None else TypeMapping(arrow, shown)


def _arguments(exp: Any, node: Any) -> list[int] | None:
    """The integer parameters of a type (``DECIMAL(12, 2)`` -> [12, 2]); None if any is not one."""
    values: list[int] = []
    for param in node.expressions:
        literal = param.this if isinstance(param, exp.DataTypeParam) else None
        if not isinstance(literal, exp.Literal) or literal.is_string:
            return None
        text = str(literal.this).lstrip("-")
        if not (text.isascii() and text.isdigit()) or len(text) > 10:
            return None
        values.append(int(literal.this))
    return values


def _max_length(exp: Any, node: Any) -> bool:
    """The only parameter is ``MAX`` (T-SQL ``varchar(max)``, ``varbinary(max)``)."""
    params = node.expressions
    if len(params) != 1 or not isinstance(params[0], exp.DataTypeParam):
        return False
    value = params[0].this
    return isinstance(value, exp.Var) and str(value.this).upper() == "MAX"


def _list(element: TypeMapping, shown: str) -> TypeMapping:
    if not element.comparable or element.unbounded_decimal:
        return _unmapped(shown)
    return replace(
        element,
        arrow=pa.list_(element.arrow),
        native=shown,
        note=element.note if element.integer_compatible else None,
        nullable=None,
    )


def _map(key: TypeMapping, value: TypeMapping, value_nullable: bool, shown: str) -> TypeMapping:
    parts = (key, value)
    if any(not part.comparable or part.read_as_text or part.unbounded_decimal for part in parts):
        return _unmapped(shown)
    arrow = pa.map_(key.arrow, pa.field("value", value.arrow, nullable=value_nullable))
    compatible = key.integer_compatible or value.integer_compatible
    return TypeMapping(
        arrow,
        shown,
        integer_compatible=compatible,
        note=f"integer accepted as a scale-0 decimal in {shown}" if compatible else None,
    )


def _struct(children: list[tuple[str, TypeMapping, bool]], shown: str) -> TypeMapping:
    if not children:
        return _unmapped(shown)
    fields: list[pa.Field] = []
    for name, child, nullable in children:
        if not child.comparable or child.read_as_text or child.unbounded_decimal:
            return _unmapped(shown)
        fields.append(pa.field(name, child.arrow, nullable=nullable))
    if len({field.name for field in fields}) != len(fields):
        return _unmapped(shown)
    compatible = any(child.integer_compatible for _, child, _ in children)
    return TypeMapping(
        pa.struct(fields),
        shown,
        integer_compatible=compatible,
        note=f"integer accepted as a scale-0 decimal in {shown}" if compatible else None,
    )


def _plain(arrow: Callable[[], pa.DataType]) -> Callable[[str], TypeMapping]:
    return lambda shown: TypeMapping(arrow(), shown)


def _as_text(*, as_json: bool = False) -> Callable[[str], TypeMapping]:
    return lambda shown: TypeMapping(pa.string(), shown, read_as_text=True, json_text=as_json)


def _fixed_decimal(precision: int, scale: int) -> Callable[[str], TypeMapping]:
    return lambda shown: TypeMapping(pa.decimal128(precision, scale), shown)


def _utc() -> pa.DataType:
    return pa.timestamp("us", tz="UTC")


def _naive() -> pa.DataType:
    return pa.timestamp("us")


# (dialect, sqlglot type name) -> mapping; dialect "" is every dialect. Anything not listed (and
# not an ARRAY, MAP, STRUCT or DECIMAL) goes through the generic map of ``engine.types``, which
# knows the plain SQL families (strings, integers, floats, booleans, dates, times, binaries).
_LEAVES: dict[tuple[str, str], Callable[[str], TypeMapping]] = {
    ("", "UTINYINT"): _plain(pa.uint8),
    ("", "FLOAT"): _plain(pa.float32),
    ("", "DOUBLE"): _plain(pa.float64),
    ("", "TIMESTAMPNTZ"): _plain(_naive),
    ("", "TIMESTAMPLTZ"): _plain(_utc),
    ("", "TIMESTAMPTZ"): _plain(_utc),
    ("", "DATETIME"): _plain(_naive),
    ("", "DATETIME2"): _plain(_naive),
    ("", "SMALLDATETIME"): _plain(_naive),
    ("", "ROWVERSION"): _plain(pa.binary),
    ("", "IMAGE"): _plain(pa.binary),
    ("", "UUID"): _as_text(),
    ("postgres", "NAME"): _plain(pa.string),
    ("postgres", "JSON"): _as_text(as_json=True),
    ("postgres", "JSONB"): _as_text(as_json=True),
    ("postgres", "INET"): _as_text(),
    ("postgres", "MONEY"): _as_text(),
    ("postgres", "INTERVAL"): _as_text(),
    ("tsql", "BIT"): _plain(pa.bool_),
    ("tsql", "MONEY"): _fixed_decimal(19, 4),
    ("tsql", "SMALLMONEY"): _fixed_decimal(10, 4),
}


# --- JSON type objects --------------------------------------------------------------------------

_SNOWFLAKE_KEYS = frozenset(
    {"type", "precision", "scale", "length", "byteLength", "nullable", "fixed"}
)
_SNOWFLAKE_LEAVES: dict[str, Callable[[], pa.DataType]] = {
    "REAL": pa.float64,
    "TEXT": pa.string,
    "BINARY": pa.binary,
    "BOOLEAN": pa.bool_,
    "DATE": pa.date32,
    "TIME": lambda: pa.time64("us"),
    "TIMESTAMP_NTZ": _naive,
    "TIMESTAMP_LTZ": _utc,
    "TIMESTAMP_TZ": _utc,
}
_DATABRICKS_KEYS: dict[str, frozenset[str]] = {
    "decimal": frozenset({"name", "precision", "scale"}),
    "char": frozenset({"name", "length"}),
    "varchar": frozenset({"name", "length"}),
    "string": frozenset({"name", "collation"}),
    "array": frozenset({"name", "element_type", "element_nullable"}),
    "map": frozenset({"name", "key_type", "value_type", "value_nullable"}),
    "struct": frozenset({"name", "fields"}),
}
_DATABRICKS_FIELD_KEYS = frozenset({"name", "type", "nullable", "comment"})
_DATABRICKS_LEAVES: dict[str, Callable[[], pa.DataType]] = {
    "string": pa.string,
    "char": pa.string,
    "varchar": pa.string,
    "binary": pa.binary,
    "boolean": pa.bool_,
    "tinyint": pa.int8,
    "smallint": pa.int16,
    "int": pa.int32,
    "bigint": pa.int64,
    "float": pa.float32,
    "double": pa.float64,
    "date": pa.date32,
    "timestamp": _utc,
    "timestamp_ltz": _utc,
    "timestamp_ntz": _naive,
}
_WORD_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def _json_mapping(dialect: str, text: str) -> TypeMapping:
    try:
        document = json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return _unmapped(text)
    if dialect == "snowflake":
        return _snowflake(document, text)
    if dialect == "databricks":
        try:
            return _databricks(document, 0)
        except RecursionError:
            return _unmapped(text)
    return _unmapped(text)


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def _snowflake(document: object, text: str) -> TypeMapping:
    """A ``SHOW COLUMNS`` ``data_type`` object: ``{"type": "FIXED", "precision": 38, ...}``."""
    if not isinstance(document, dict) or not set(document) <= _SNOWFLAKE_KEYS:
        return _unmapped(text)
    kind = document.get("type")
    if not isinstance(kind, str) or not _is_word(kind):
        return _unmapped(text)
    nullable = document.get("nullable")
    own = nullable if isinstance(nullable, bool) else None
    if kind == "FIXED":
        precision, scale = _integer(document, "precision"), _integer(document, "scale")
        if precision is None or scale is None:
            return _unmapped(text)
        found = _decimal("snowflake", precision, scale, f"NUMBER({precision},{scale})")
        return replace(found, nullable=own)
    leaf = _SNOWFLAKE_LEAVES.get(kind)
    if leaf is None:
        return replace(_unmapped(kind), nullable=own)
    return TypeMapping(leaf(), kind, nullable=own)


def _databricks_decimal(document: dict[str, Any]) -> TypeMapping:
    precision, scale = _integer(document, "precision"), _integer(document, "scale")
    if precision is None or scale is None:
        return _unmapped("decimal")
    return _decimal("databricks", precision, scale, f"decimal({precision},{scale})")


def _databricks_array(document: dict[str, Any], depth: int) -> TypeMapping:
    element = _databricks(document.get("element_type"), depth + 1)
    nullable = _flag(document, "element_nullable")
    shown = _shown(f"array<{element.native}>")
    if not element.comparable or nullable is None:
        return _unmapped(shown)
    # A Databricks element is never read as text or unbounded, so the list is comparable.
    listed = _list(element, shown)
    return replace(listed, arrow=pa.list_(pa.field("element", element.arrow, nullable)))


def _databricks_map(document: dict[str, Any], depth: int) -> TypeMapping:
    key = _databricks(document.get("key_type"), depth + 1)
    value = _databricks(document.get("value_type"), depth + 1)
    nullable = _flag(document, "value_nullable")
    shown = _shown(f"map<{key.native},{value.native}>")
    if nullable is None:
        return _unmapped(shown)
    return _map(key, value, nullable, shown)


def _databricks(document: object, depth: int) -> TypeMapping:
    """A ``DESCRIBE TABLE ... AS JSON`` type object: ``{"name": "decimal", "precision": 10}``."""
    if depth > MAX_DEPTH or not isinstance(document, dict):
        return _unmapped("unknown")
    name = document.get("name")
    if not isinstance(name, str) or not _is_word(name):
        return _unmapped("unknown")
    allowed = _DATABRICKS_KEYS.get(name, frozenset({"name"}))
    if not set(document) <= allowed:
        return _unmapped(name)
    if name == "decimal":
        return _databricks_decimal(document)
    if name == "array":
        return _databricks_array(document, depth)
    if name == "map":
        return _databricks_map(document, depth)
    if name == "struct":
        return _databricks_struct(document.get("fields"), depth)
    if (
        name in ("char", "varchar")
        and "length" in document
        and _integer(document, "length") is None
    ):
        return _unmapped(name)
    if name == "string" and not isinstance(document.get("collation", ""), str):
        return _unmapped(name)
    leaf = _DATABRICKS_LEAVES.get(name)
    return _unmapped(name) if leaf is None else TypeMapping(leaf(), name)


def _databricks_struct(fields: object, depth: int) -> TypeMapping:
    if not isinstance(fields, list):
        return _unmapped("struct")
    children: list[tuple[str, TypeMapping, bool]] = []
    for item in fields:
        if not isinstance(item, dict) or not set(item) <= _DATABRICKS_FIELD_KEYS:
            return _unmapped("struct")
        name, nullable = item.get("name"), item.get("nullable", True)
        if not isinstance(name, str) or not name or not isinstance(nullable, bool):
            return _unmapped("struct")
        if not isinstance(item.get("comment", ""), (str, type(None))):
            return _unmapped("struct")
        children.append((name, _databricks(item.get("type"), depth + 1), nullable))
    shown = _shown(
        "struct<" + ",".join(f"{name}:{child.native}" for name, child, _ in children) + ">"
    )
    return _struct(children, shown)


def _integer(document: Mapping[str, object], key: str) -> int | None:
    value = document.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _flag(document: Mapping[str, object], key: str) -> bool | None:
    value = document.get(key, True)
    return value if isinstance(value, bool) else None


def _is_word(text: str) -> bool:
    return 0 < len(text) <= 64 and set(text) <= _WORD_CHARACTERS


# --- helpers ------------------------------------------------------------------------------------


def _shown(text: str) -> str:
    """The native type text a report may show: one line, at most ``MAX_SHOWN`` characters."""
    line = " ".join(text.split())
    return line if len(line) <= MAX_SHOWN else line[: MAX_SHOWN - 3] + "..."


def _unmapped(text: str) -> TypeMapping:
    return TypeMapping(pa.null(), _shown(text), comparable=False)


def _unsupported(shown: str, why: str) -> TypeMapping:
    return TypeMapping(pa.null(), shown, note=why, comparable=False)


def _sqlglot() -> tuple[Any, Any]:
    try:
        import sqlglot
        from sqlglot import exp
    except ImportError:
        raise ExtraNotInstalledError("postgres", "reading a live table's column types") from None
    return sqlglot, exp


__all__ = [
    "DIALECT_KEY",
    "INTEGER_COMPATIBLE_KEY",
    "MAX_DECIMAL_PRECISION",
    "NATIVE_TYPE_KEY",
    "READ_AS_TEXT_KEY",
    "UNBOUNDED_DECIMAL_KEY",
    "UNBOUNDED_NOTE",
    "UNSUPPORTED_KEY",
    "TypeMapping",
    "map_type",
    "mapping",
    "postgres_mapping",
    "postgres_type_text",
    "read_as_text",
    "readable",
    "settle_decimals",
]
