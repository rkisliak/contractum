"""The per-dialect type map: four golden tables, the decimal rules, the never-raise property."""

from __future__ import annotations

import builtins
import json
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from unit.sources.live.golden_types import GOLDEN, POSTGRES, UNMAPPED_REQUIRED, PostgresRow, Row

from contractum.errors import DataLoadError, ExtraNotInstalledError
from contractum.sources.live import typemap
from contractum.sources.live.typemap import (
    DIALECT_KEY,
    INTEGER_COMPATIBLE_KEY,
    NATIVE_TYPE_KEY,
    READ_AS_TEXT_KEY,
    UNBOUNDED_DECIMAL_KEY,
    UNSUPPORTED_KEY,
)

DIALECTS = ("postgres", "tsql", "snowflake", "databricks")
_DECIMAL_SPELLING = {
    "postgres": "numeric({p},{s})",
    "tsql": "decimal({p},{s})",
    "snowflake": "NUMBER({p},{s})",
    "databricks": "decimal({p},{s})",
}


def _check(found: typemap.TypeMapping, row: Row | PostgresRow) -> None:
    assert found.native == (getattr(row, "shown", None) or row.native)
    assert found.arrow == row.arrow
    assert found.read_as_text is row.read_as_text
    assert found.note == row.note
    assert found.comparable is row.comparable


@pytest.mark.parametrize("row", POSTGRES, ids=lambda row: row.native)
def test_every_postgres_golden_row_maps_as_frozen(row: PostgresRow) -> None:
    _check(typemap.postgres_mapping(*row.catalog), row)


@pytest.mark.parametrize(
    ("dialect", "row"),
    [(dialect, row) for dialect, rows in GOLDEN.items() for row in rows],
    ids=lambda value: value if isinstance(value, str) else value.native[:40],
)
def test_every_text_golden_row_maps_as_frozen(dialect: str, row: Row) -> None:
    _check(typemap.mapping(dialect, row.native), row)


def test_each_golden_table_pins_the_unmapped_types_it_must() -> None:
    tables: dict[str, list[Any]] = {"postgres": POSTGRES, **GOLDEN}
    assert set(tables) == set(DIALECTS)
    for dialect, required in UNMAPPED_REQUIRED.items():
        pinned = {row.native for row in tables[dialect] if not row.comparable}
        assert required <= pinned, dialect


@settings(max_examples=200)
@given(st.sampled_from(DIALECTS), st.integers(1, 38), st.data())
def test_decimals_follow_the_scale_zero_rule(dialect: str, precision: int, data: Any) -> None:
    scale = data.draw(st.integers(0, precision))
    text = _DECIMAL_SPELLING[dialect].format(p=precision, s=scale)

    found = typemap.mapping(dialect, text)

    if scale == 0 and precision <= 18:
        assert found.arrow == pa.int64()
        assert not found.integer_compatible
    else:
        assert found.arrow == pa.decimal128(precision, scale)
        assert found.integer_compatible is (scale == 0)
    assert found.comparable


@settings(max_examples=100)
@given(st.sampled_from(DIALECTS), st.integers(39, 76), st.data())
def test_precision_above_38_is_unsupported_never_widened(
    dialect: str, precision: int, data: Any
) -> None:
    scale = data.draw(st.integers(0, precision))
    text = _DECIMAL_SPELLING[dialect].format(p=precision, s=scale)

    field = typemap.map_type(dialect, text, True, name="amount")

    assert field.type == pa.null()
    assert field.metadata[UNSUPPORTED_KEY] == f"precision {precision} is above 38".encode()
    assert field.metadata[NATIVE_TYPE_KEY] == text.encode()


@pytest.mark.parametrize(
    ("text", "arrow"),
    [
        ("float", pa.float64()),
        ("FLOAT", pa.float64()),
        ("real", pa.float32()),
        ("float(1)", pa.float32()),
        ("float(24)", pa.float32()),
        ("float(25)", pa.float64()),
        ("float(53)", pa.float64()),
        ("float(54)", pa.null()),
        ("float(0)", pa.null()),
        ("float(x)", pa.null()),
        ("float(24", pa.null()),
    ],
)
def test_tsql_float_is_read_from_the_catalog_word_before_sqlglot(
    text: str, arrow: pa.DataType
) -> None:
    assert typemap.mapping("tsql", text).arrow == arrow


@pytest.mark.parametrize(
    ("dialect", "text", "note"),
    [
        ("postgres", "numeric(2,5)", "a scale above the precision is not supported"),
        ("postgres", "numeric(0,0)", "precision 0 is below 1"),
        ("databricks", '{"name":"decimal","precision":5,"scale":-2}', None),
    ],
)
def test_out_of_range_decimals_are_not_comparable(
    dialect: str, text: str, note: str | None
) -> None:
    found = typemap.mapping(dialect, text)

    assert not found.comparable
    if note is not None:
        assert found.note == note


def test_a_negative_scale_is_not_supported() -> None:
    found = typemap._decimal("postgres", 5, -2, "numeric(5,-2)")

    assert not found.comparable
    assert found.note == "a negative scale is not supported"


@pytest.mark.parametrize(
    ("dialect", "default"),
    [("tsql", pa.int64()), ("databricks", pa.int64()), ("snowflake", pa.decimal128(38, 0))],
)
def test_a_decimal_without_precision_takes_the_dialect_default(
    dialect: str, default: pa.DataType
) -> None:
    assert typemap.mapping(dialect, "decimal").arrow == default


# --- never raises -------------------------------------------------------------------------------


@settings(max_examples=300, deadline=None)
@given(st.sampled_from(DIALECTS), st.text(max_size=80))
def test_map_type_never_raises_for_any_text(dialect: str, text: str) -> None:
    field = typemap.map_type(dialect, text, True, name="c")

    assert field.name == "c"
    if field.type == pa.null():
        assert NATIVE_TYPE_KEY in field.metadata


_JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers(-100, 100) | st.text(max_size=12),
    lambda children: (
        st.lists(children, max_size=4)
        | st.dictionaries(
            st.sampled_from(
                [
                    "type",
                    "name",
                    "precision",
                    "scale",
                    "nullable",
                    "length",
                    "fields",
                    "element_type",
                    "element_nullable",
                    "key_type",
                    "value_type",
                    "value_nullable",
                    "comment",
                    "collation",
                    "other",
                ]
            ),
            children,
            max_size=5,
        )
    ),
    max_leaves=20,
)
_NAMES = st.sampled_from(
    ["FIXED", "TEXT", "decimal", "array", "map", "struct", "int", "string", "VARIANT", "x y"]
)


@settings(max_examples=300, deadline=None)
@given(
    st.sampled_from(DIALECTS),
    st.one_of(
        _JSON_VALUES,
        st.fixed_dictionaries({"type": _NAMES}, optional={"precision": _JSON_VALUES}),
        st.fixed_dictionaries({"name": _NAMES}, optional={"element_type": _JSON_VALUES}),
    ),
)
def test_map_type_never_raises_for_any_json_type_object(dialect: str, document: Any) -> None:
    text = "{" + json.dumps(document) if not isinstance(document, dict) else json.dumps(document)

    field = typemap.map_type(dialect, text, False, name="c")

    assert field.name == "c"


@pytest.mark.parametrize(
    "text",
    [
        '{"type": NaN}',
        '{"type": "FIXED", "precision": true, "scale": 0}',
        '{"type": "FIXED"}',
        '{"type": "no way"}',
        '{"type": 5}',
        "[1, 2]",
        "{" * 5000 + "}" * 5000,
        "x" * 9000,
    ],
)
def test_malformed_snowflake_json_is_unmapped(text: str) -> None:
    assert not typemap.mapping("snowflake", text).comparable


@pytest.mark.parametrize(
    "document",
    [
        {"name": "array", "element_type": {"name": "int"}, "element_nullable": "yes"},
        {"name": "array", "element_type": {"name": "variant"}},
        {
            "name": "map",
            "key_type": {"name": "string"},
            "value_type": {"name": "int"},
            "value_nullable": 1,
        },
        {"name": "map", "key_type": {"name": "variant"}, "value_type": {"name": "int"}},
        {"name": "struct", "fields": "a"},
        {"name": "struct", "fields": []},
        {"name": "struct", "fields": [{"name": "a"}]},
        {"name": "struct", "fields": [{"name": "", "type": {"name": "int"}}]},
        {"name": "struct", "fields": [{"name": "a", "type": {"name": "int"}, "nullable": "no"}]},
        {"name": "struct", "fields": [{"name": "a", "type": {"name": "int"}, "comment": 3}]},
        {"name": "struct", "fields": [{"name": "a", "type": {"name": "int"}, "x": 1}]},
        {
            "name": "struct",
            "fields": [
                {"name": "a", "type": {"name": "int"}},
                {"name": "a", "type": {"name": "string"}},
            ],
        },
        {"name": "struct", "fields": [1]},
        {"name": "decimal", "precision": 10},
        {"name": "varchar", "length": "5"},
        {"name": "string", "collation": 5},
        {"name": 3},
        {"name": "bad name"},
        [1],
    ],
)
def test_malformed_databricks_json_is_unmapped(document: Any) -> None:
    assert not typemap.mapping("databricks", json.dumps(document)).comparable


def test_a_json_type_object_of_another_dialect_is_unmapped() -> None:
    assert not typemap.mapping("postgres", '{"type": "TEXT"}').comparable


def test_deep_databricks_nesting_is_unmapped() -> None:
    document: dict[str, Any] = {"name": "int"}
    for _ in range(40):
        document = {"name": "array", "element_type": document, "element_nullable": True}

    assert not typemap.mapping("databricks", json.dumps(document)).comparable


def test_deep_type_text_is_unmapped() -> None:
    text = "array<" * 40 + "int" + ">" * 40

    assert not typemap.mapping("databricks", text).comparable


def test_a_parser_recursion_error_is_unmapped(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise RecursionError

    monkeypatch.setattr(typemap, "_tree", explode)
    assert not typemap.mapping("postgres", "integer").comparable
    monkeypatch.setattr(typemap, "_databricks", explode)
    assert not typemap.mapping("databricks", '{"name": "int"}').comparable


@pytest.mark.parametrize(
    "text",
    [
        "map<int>",
        "struct<>",
        "struct<a>",
        "struct<int>",
        "geometry(Point)",
        "vector(float, 3)",
        "decimal(1,2,3)",
        "varchar(1.5)",
        "varchar(12345678901)",
    ],
)
def test_odd_type_shapes_are_unmapped(text: str) -> None:
    dialect = "databricks" if text.startswith(("map", "struct")) else "postgres"

    assert not typemap.mapping(dialect, text).comparable


# --- fields and metadata ------------------------------------------------------------------------


def test_an_unmapped_field_names_its_native_type_and_dialect() -> None:
    field = typemap.map_type("postgres", "xml", True, name="doc")

    assert field == pa.field("doc", pa.null())
    assert field.metadata == {NATIVE_TYPE_KEY: b"xml", DIALECT_KEY: b"postgres"}
    assert not typemap.readable(field)


def test_integer_compatible_unbounded_and_text_fields_carry_their_keys() -> None:
    wide = typemap.map_type("snowflake", "NUMBER(38,0)", False, name="id")
    unbounded = typemap.map_type("postgres", "numeric", True, name="amount")
    doc = typemap.map_type("postgres", "jsonb", True, name="doc")
    key = typemap.map_type("postgres", "uuid", True, name="key")

    assert wide.metadata == {INTEGER_COMPATIBLE_KEY: b"NUMBER(38,0)"}
    assert not wide.nullable
    assert unbounded.metadata[UNBOUNDED_DECIMAL_KEY] == b"numeric"
    assert typemap.read_as_text(unbounded) == "text"
    assert doc.metadata[READ_AS_TEXT_KEY] == b"json"
    assert typemap.read_as_text(key) == "text"
    assert typemap.read_as_text(wide) is None
    assert typemap.map_type("postgres", "integer", True, name="n").metadata is None


def test_the_json_nullable_flag_wins_over_the_caller() -> None:
    text = '{"type":"TEXT","length":5,"byteLength":20,"nullable":false,"fixed":false}'

    assert not typemap.map_type("snowflake", text, True, name="c").nullable


def test_a_long_native_type_is_shortened_for_reports() -> None:
    text = "x" * 500

    field = typemap.map_type("postgres", text, True, name="c")

    shown = field.metadata[NATIVE_TYPE_KEY].decode()
    assert len(shown) == typemap.MAX_SHOWN
    assert shown.endswith("...")


def test_an_enum_is_read_as_text() -> None:
    found = typemap.postgres_mapping("mood", "E", "e", -1, None, -1)

    assert found.arrow == pa.string()
    assert found.read_as_text
    assert found.native == "enum mood"


def test_scale_zero_decimals_inside_nested_types_keep_the_integer_note() -> None:
    listed = typemap.mapping("postgres", "numeric(30,0)[]")
    mapped = typemap.mapping("databricks", "map<string,decimal(30,0)>")
    nested = typemap.mapping("databricks", "struct<a:decimal(30,0)>")

    assert listed.integer_compatible
    assert listed.note == "integer accepted as numeric(30,0)[]"
    assert mapped.integer_compatible
    assert "scale-0 decimal" in (mapped.note or "")
    assert nested.integer_compatible


def test_text_values_cannot_hide_inside_maps_or_structs() -> None:
    assert not typemap.mapping("postgres", "map<uuid,int>").comparable
    assert not typemap.mapping("databricks", "struct<a:interval day>").comparable


def test_without_sqlglot_the_extra_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def no_sqlglot(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "sqlglot" or name.startswith("sqlglot."):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_sqlglot)
    with pytest.raises(ExtraNotInstalledError):
        typemap.map_type("postgres", "integer", True, name="c")


# --- unbounded decimals in a sample -------------------------------------------------------------


def _unbounded(values: list[str | None]) -> pa.Table:
    field = typemap.map_type("postgres", "numeric", True, name="amount")
    return pa.Table.from_arrays([pa.array(values, pa.string())], schema=pa.schema([field]))


def test_unbounded_decimal_text_becomes_the_exact_decimal_it_needs() -> None:
    settled = typemap.settle_decimals(_unbounded(["1.50", "-123.4", None, "1E+3", "0.005"]))

    field = settled.schema.field("amount")
    assert field.type == pa.decimal128(7, 3)
    assert field.metadata[UNBOUNDED_DECIMAL_KEY] == b"numeric"
    assert settled.column("amount").to_pylist() == [
        Decimal("1.500"),
        Decimal("-123.400"),
        None,
        Decimal("1000.000"),
        Decimal("0.005"),
    ]


def test_an_empty_unbounded_column_is_the_smallest_decimal() -> None:
    settled = typemap.settle_decimals(_unbounded([None]))

    assert settled.schema.field("amount").type == pa.decimal128(1, 0)


def test_unbounded_values_beyond_38_digits_are_not_comparable_never_rounded() -> None:
    settled = typemap.settle_decimals(_unbounded(["1" * 30 + "." + "1" * 10]))

    field = settled.schema.field("amount")
    assert field.type == pa.null()
    assert field.metadata[UNSUPPORTED_KEY] == b"values need more than 38 digits"
    assert field.metadata[NATIVE_TYPE_KEY] == b"numeric"
    assert settled.column("amount").null_count == 1


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "not a number"])
def test_nan_or_infinity_in_an_unbounded_column_names_the_column(value: str) -> None:
    table = _unbounded(["1", value])
    with pytest.raises(DataLoadError, match="'amount'"):
        typemap.settle_decimals(table)


def test_settle_decimals_leaves_other_columns_alone() -> None:
    table = pa.table({"a": pa.array(["1.5"])})

    assert typemap.settle_decimals(table) is table
