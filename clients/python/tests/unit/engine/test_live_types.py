"""Live catalog types in the engine: uncomparable columns, integer-compatible and wide decimals.

The engine reads only Arrow field metadata; the keys are literals in ``engine.backend`` because the
engine may not import ``contractum.sources.live``.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pytest
from support.engine import prop, run_properties
from support.odcs import contract_doc

from contractum.engine import backend
from contractum.engine.arrow_backend import ArrowBackend
from contractum.engine.plan import PlanOptions, plan
from contractum.odcs import find_object
from contractum.report.model import Report
from contractum.sources import load_dataset
from contractum.sources.live import SourceDescriptor, TableRef, typemap
from contractum.sources.live.limits import SampleLimits
from contractum.sources.live.redact import Redactor
from contractum.sources.live.sqlbase import SqlSource
from contractum.testing import TestOptions, run_test

_XML = "type not comparable: native type xml (postgres)"


def _field(native: str, name: str, nullable: bool = True, dialect: str = "postgres") -> pa.Field:
    return typemap.map_type(dialect, native, nullable, name=name)


def _table(fields: Sequence[pa.Field], columns: dict[str, list[Any]]) -> pa.Table:
    schema = pa.schema(fields)
    arrays = [
        pa.nulls(len(next(iter(columns.values()))))
        if pa.types.is_null(field.type)
        else pa.array(columns[field.name], type=field.type)
        for field in fields
    ]
    return pa.Table.from_arrays(arrays, schema=schema)


def test_the_engine_keys_equal_the_typemap_keys() -> None:
    assert backend.NATIVE_TYPE_KEY == typemap.NATIVE_TYPE_KEY
    assert backend.DIALECT_KEY == typemap.DIALECT_KEY
    assert backend.UNSUPPORTED_KEY == typemap.UNSUPPORTED_KEY
    assert backend.INTEGER_COMPATIBLE_KEY == typemap.INTEGER_COMPATIBLE_KEY
    assert backend.UNBOUNDED_DECIMAL_KEY == typemap.UNBOUNDED_DECIMAL_KEY
    assert typemap.READ_AS_TEXT_KEY not in backend.ENGINE_METADATA_KEYS


# --- not comparable ------------------------------------------------------------------------------


def test_every_check_on_a_column_that_is_not_comparable_is_skipped_with_the_native_type() -> None:
    table = _table([_field("integer", "id"), _field("xml", "doc")], {"id": [1, 2]})
    properties = [
        prop("id", "integer"),
        prop(
            "doc",
            "string",
            required=True,
            unique=True,
            physicalType="xml",
            logicalTypeOptions={"maxLength": 3},
        ),
    ]

    outcomes = run_properties(properties, table)

    doc = {key: value for key, value in outcomes.items() if key.startswith("t.doc.")}
    assert outcomes["t.doc.present"].status == "passed"
    skipped = {key: value for key, value in doc.items() if key != "t.doc.present"}
    assert len(skipped) >= 4
    for outcome in skipped.values():
        assert outcome.status == "skipped"
        assert outcome.skipped_reason == _XML
    assert outcomes["t.id.type"].status == "passed"


def test_a_key_or_metric_over_a_column_that_is_not_comparable_is_skipped() -> None:
    table = _table([_field("integer", "id"), _field("point", "pos")], {"id": [1, 2]})
    obj = [
        {
            "name": "t",
            "properties": [
                {
                    "name": "id",
                    "logicalType": "integer",
                    "primaryKey": True,
                    "primaryKeyPosition": 1,
                },
                {"name": "pos", "primaryKey": True, "primaryKeyPosition": 2},
            ],
            "quality": [
                {
                    "metric": "duplicateValues",
                    "mustBe": 0,
                    "arguments": {"properties": ["id", "pos"]},
                }
            ],
        }
    ]
    the_plan = plan(find_object(contract_doc(schema=obj)), PlanOptions())
    outcomes = ArrowBackend(table).evaluate(the_plan.checks, backend.RunOptions())

    by_rule = {outcome.rule: outcome for outcome in outcomes}
    assert by_rule["primary_key"].status == "skipped"
    assert by_rule["primary_key"].skipped_reason == (
        "type not comparable: native type point (postgres)"
    )
    metric = next(outcome for outcome in outcomes if outcome.category == "quality")
    assert metric.status == "skipped"


def test_a_column_that_is_not_comparable_is_named_by_the_extra_columns_check() -> None:
    table = _table(
        [_field("integer", "id"), _field("xml", "doc"), _field("point", "pos")], {"id": [1]}
    )

    outcomes = run_properties([prop("id", "integer")], table)

    extra = outcomes["t.extra_columns"]
    assert extra.status == "warning"
    assert extra.message == (
        "2 columns are not in the contract: doc (type not comparable: native type xml "
        "(postgres)), pos (type not comparable: native type point (postgres))"
    )


def test_an_unsupported_precision_names_why() -> None:
    table = _table([_field("numeric(40,5)", "amount")], {"amount": [None]})

    outcomes = run_properties([prop("amount", "number")], table)

    assert outcomes["t.amount.type"].skipped_reason == (
        "type not comparable: native type numeric(40,5) (postgres): precision 40 is above 38"
    )


def test_a_native_type_without_dialect_is_still_named() -> None:
    field = pa.field("c", pa.null(), metadata={backend.NATIVE_TYPE_KEY: b"blob"})
    table = pa.Table.from_arrays([pa.nulls(1)], schema=pa.schema([field]))

    outcomes = run_properties([prop("c", "string")], table)

    assert outcomes["t.c.type"].skipped_reason == "type not comparable: native type blob"


# --- integer-compatible decimals -----------------------------------------------------------------


def test_a_scale_zero_decimal_marked_integer_compatible_holds_a_contract_integer() -> None:
    table = _table(
        [_field("NUMBER(38,0)", "id", dialect="snowflake")], {"id": [Decimal(1), Decimal(2)]}
    )

    outcome = run_properties([prop("id", "integer")], table)["t.id.type"]

    assert outcome.status == "passed"
    assert outcome.message == "integer accepted as NUMBER(38,0)"


def test_a_plain_decimal_without_the_mark_still_fails_a_contract_integer() -> None:
    table = pa.table({"id": pa.array([Decimal(1)], pa.decimal128(38, 0))})

    assert run_properties([prop("id", "integer")], table)["t.id.type"].status == "failed"


def test_the_integer_mark_does_not_accept_a_string_or_a_scaled_type() -> None:
    field = pa.field(
        "id", pa.decimal128(38, 2), metadata={backend.INTEGER_COMPATIBLE_KEY: b"NUMBER(38,0)"}
    )
    table = pa.Table.from_arrays([pa.array([Decimal(1)], field.type)], schema=pa.schema([field]))

    outcomes = run_properties([prop("id", "integer")], table)

    assert outcomes["t.id.type"].status == "failed"


def test_integer_items_of_a_scale_zero_decimal_array_are_accepted() -> None:
    field = _field("numeric(30,0)[]", "ids")
    table = pa.Table.from_arrays([pa.array([[Decimal(1)]], field.type)], schema=pa.schema([field]))
    properties = [prop("ids", "array", items={"logicalType": "integer"})]

    outcomes = run_properties(properties, table)

    items = next(value for key, value in outcomes.items() if key.startswith("t.ids[].type"))
    assert items.status == "passed"
    assert items.message == "integer accepted as numeric(30,0)[]"


# --- unbounded PostgreSQL numeric ---------------------------------------------------------------


def _unbounded_tables() -> list[pa.Table]:
    """The same column as a schema-only run sees it (text) and as a sample settles it."""
    field = _field("numeric", "amount")
    schema_only = pa.schema([field]).empty_table()
    text = pa.Table.from_arrays([pa.array(["1.5", "2"], pa.string())], schema=pa.schema([field]))
    return [schema_only, typemap.settle_decimals(text)]


@pytest.mark.parametrize("table", _unbounded_tables(), ids=["schema-only", "sample"])
@pytest.mark.parametrize(
    ("logical", "physical", "type_status", "message", "physical_status"),
    [
        ("number", "numeric", "passed", None, "passed"),
        ("integer", "decimal", "failed", "numeric without scale accepts fractions", "passed"),
        (
            "string",
            "numeric(10,2)",
            "failed",
            "column type numeric does not hold string values",
            "failed",
        ),
    ],
)
def test_an_unbounded_numeric_holds_numbers_but_not_integers(
    table: pa.Table,
    logical: str,
    physical: str,
    type_status: str,
    message: str | None,
    physical_status: str,
) -> None:
    outcomes = run_properties([prop("amount", logical, physicalType=physical)], table)

    assert outcomes["t.amount.type"].status == type_status
    assert outcomes["t.amount.type"].message == message
    assert outcomes["t.amount.type"].observed == "numeric"
    assert outcomes["t.amount.physical_type"].status == physical_status


def test_an_unbounded_numeric_passes_a_strict_number() -> None:
    table = _unbounded_tables()[0]

    outcomes = run_properties([prop("amount", "number")], table, strict_types=True)

    assert outcomes["t.amount.type"].status == "passed"


def test_value_checks_judge_the_exact_decimals_of_a_sample() -> None:
    table = _unbounded_tables()[1]

    outcomes = run_properties(
        [prop("amount", "number", logicalTypeOptions={"maximum": 1.75})], table
    )

    maximum = outcomes["t.amount.range"]
    assert maximum.status == "failed"
    assert maximum.failed_rows == 1


# --- files and frames cannot fake the live metadata ---------------------------------------------


def test_a_file_or_frame_cannot_use_the_live_metadata_to_skip_or_pass_checks() -> None:
    marked = pa.schema(
        [
            pa.field("doc", pa.int64(), metadata={backend.NATIVE_TYPE_KEY: b"xml", b"own": b"1"}),
            pa.field("id", pa.decimal128(38, 0), metadata={backend.INTEGER_COMPATIBLE_KEY: b"x"}),
        ],
        metadata={b"table": b"kept"},
    )
    table = pa.Table.from_arrays(
        [pa.array([1]), pa.array([Decimal(1)], pa.decimal128(38, 0))], schema=marked
    )

    loaded = load_dataset(table)
    report = run_test(_contract({"doc": "string", "id": "integer"}), table)

    assert loaded.schema.field("doc").metadata == {b"own": b"1"}
    assert loaded.schema.field("id").metadata is None
    assert loaded.table.schema.metadata == {b"table": b"kept"}
    statuses = {check.id: check.status for check in report.checks}
    assert statuses["orders.doc.type"] == "failed"
    assert statuses["orders.id.type"] == "failed"


def test_an_unmarked_local_dataset_is_returned_unchanged() -> None:
    table = pa.table({"a": [1]})

    assert load_dataset(table).table is table


# --- end to end over a SQL source ----------------------------------------------------------------


class _TypedAdapter:
    """A fake SQL engine whose catalog says ``catalog`` and whose rows are ``rows``."""

    label = "FakeSQL"
    user = "reader"
    default_schema = "public"
    statement_timeout = 600
    missing_table_hint = "pass --table SCHEMA.TABLE"

    def __init__(self, catalog: dict[str, str], rows: dict[str, list[Any]]) -> None:
        self.descriptor = SourceDescriptor(
            "postgres", "db.example", 5432, "shop", None, "none", "x"
        )
        self.redactor = Redactor()
        self.catalog = catalog
        self.rows = rows
        self.selected: list[list[str]] = []

    def connect(self) -> None:
        return None

    def notice_before_sample(self) -> str | None:
        return None

    def limit_statements(self, seconds: int) -> None:
        return None

    def classify_connect_error(self, exc: Exception) -> str:
        return "connect"

    def is_cancelled(self, exc: Exception) -> bool:
        return False

    def sign_in_hint(self) -> str:
        return ""

    def resolve_rows(self, schema: str | None, table: str) -> list[tuple[str, str, object]]:
        return [("public", table, 1)]

    def name_rows(self, schema: str | None) -> list[tuple[str, str, object]]:
        return []

    def table_rows(self, schema: str) -> list[str]:
        return []

    def columns(self, ref: TableRef, handle: object) -> pa.Schema:
        return pa.schema([_field(native, name) for name, native in self.catalog.items()])

    def sample(self, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> Iterator[pa.Table]:
        self.selected.append([field.name for field in fields])
        count = len(next(iter(self.rows.values())))
        arrays = [
            pa.nulls(count)
            if pa.types.is_null(field.type)
            else pa.array(
                [None if value is None else str(value) for value in self.rows[field.name]]
                if typemap.read_as_text(field)
                else self.rows[field.name],
                type=field.type,
            )
            for field in fields
        ]
        yield pa.Table.from_arrays(arrays, schema=pa.schema(fields))

    def cancel(self) -> None:
        return None

    def close(self) -> None:
        return None


def _contract(types: dict[str, str], **extra: Any) -> dict[str, Any]:
    properties = [
        {"name": name, "logicalType": logical, **extra} for name, logical in types.items()
    ]
    return contract_doc(schema=[{"name": "orders", "properties": properties}])


def _run(adapter: _TypedAdapter, contract: dict[str, Any], **options: Any) -> Report:
    return run_test(contract, SqlSource(adapter), options=TestOptions(**options))


_CATALOG = {"id": "integer", "amount": "numeric", "doc": "xml", "pos": "point"}
_ROWS: dict[str, list[Any]] = {
    "id": [1, 2],
    "amount": [Decimal("1.50"), Decimal("20")],
    "doc": ["<a/>", "<b/>"],
    "pos": ["(1,2)", "(3,4)"],
}


@pytest.mark.parametrize("schema_only", [True, False])
def test_unreferenced_columns_that_are_not_comparable_never_abort_the_run(
    schema_only: bool,
) -> None:
    adapter = _TypedAdapter(_CATALOG, _ROWS)

    report = _run(
        adapter, _contract({"id": "integer", "amount": "number"}), schema_only=schema_only
    )

    statuses = {check.id: check.status for check in report.checks}
    assert statuses["orders.id.type"] == "passed"
    assert statuses["orders.amount.type"] == "passed"
    extra = next(check for check in report.checks if check.rule == "extra_columns")
    assert extra.status == "warning"
    assert "doc (type not comparable: native type xml (postgres))" in (extra.message or "")
    assert "pos (type not comparable: native type point (postgres))" in (extra.message or "")
    assert report.summary.failed == 0
    if not schema_only:
        assert adapter.selected == [["id", "amount"]]


def test_a_referenced_column_that_is_not_comparable_is_skipped_and_never_read() -> None:
    adapter = _TypedAdapter(_CATALOG, _ROWS)

    report = _run(adapter, _contract({"doc": "string"}, required=True), extra="allow")

    checks = {check.id: check for check in report.checks}
    assert checks["orders.doc.present"].status == "passed"
    for check_id in ("orders.doc.type", "orders.doc.required"):
        assert checks[check_id].status == "skipped"
        assert checks[check_id].skipped_reason == _XML
    assert adapter.selected == [["id"]]
    assert report.dataset.rows_tested == 2


def test_a_table_of_only_uncomparable_columns_still_counts_its_rows() -> None:
    adapter = _TypedAdapter({"doc": "xml"}, {"doc": ["<a/>", "<b/>", "<c/>"]})

    report = _run(adapter, _contract({"doc": "string"}))

    assert adapter.selected == [["doc"]]
    assert report.dataset.rows_tested == 3
    assert report.summary.failed == 0


def test_the_sample_settles_an_unbounded_numeric_into_an_exact_decimal() -> None:
    adapter = _TypedAdapter({"amount": "numeric"}, {"amount": [Decimal("1.50"), Decimal("20")]})
    source = SqlSource(adapter)
    ref = source.resolve(["orders"])

    read = source.read(ref, ["amount"], SampleLimits(100, 60))

    assert read.table.schema.field("amount").type == pa.decimal128(4, 2)
    assert read.table.column("amount").to_pylist() == [Decimal("1.50"), Decimal("20.00")]


def test_an_unbounded_numeric_against_a_contract_integer_fails_in_both_modes() -> None:
    for schema_only in (True, False):
        adapter = _TypedAdapter({"amount": "numeric"}, {"amount": [Decimal("1"), Decimal("2")]})

        report = _run(adapter, _contract({"amount": "integer"}), schema_only=schema_only)

        check = next(check for check in report.checks if check.id == "orders.amount.type")
        assert check.status == "failed"
        assert check.message == "numeric without scale accepts fractions"
