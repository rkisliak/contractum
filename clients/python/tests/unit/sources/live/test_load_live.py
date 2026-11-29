"""``load_dataset`` with a live source: table choice, column spelling, schema-only and typemap."""

from __future__ import annotations

import json
from collections.abc import Sequence
from types import TracebackType
from typing import Any, Self

import pyarrow as pa
import pytest
from support.odcs import contract_doc
from support.reports import schema_errors

from contractum.engine.quality import WHOLE_TABLE_REASON
from contractum.errors import DataLoadError, UsageError
from contractum.report import json_out
from contractum.report.model import SourceInfo
from contractum.sources import load_dataset
from contractum.sources.live import (
    DEFAULT_ROWS,
    LiveSource,
    ProbeResult,
    ReadResult,
    SampleLimits,
    SourceDescriptor,
    TableRef,
    typemap,
)
from contractum.testing import TestOptions, run_test

_SCHEMA = pa.schema([pa.field("Id", pa.int32(), nullable=False), pa.field("name", pa.string())])


class _FakeSource:
    descriptor = SourceDescriptor("postgres", "db.example", 5432, "shop", None, "none", "test")

    def __init__(self, rows: int = 3) -> None:
        self.rows = rows
        self.resolved: list[Sequence[str]] = []
        self.reads: list[tuple[Sequence[str], SampleLimits]] = []

    def probe(self, table: str | None = None, timeout: int | None = None) -> ProbeResult:
        return ProbeResult(())

    def resolve(self, candidates: Sequence[str]) -> TableRef:
        self.resolved.append(tuple(candidates))
        return TableRef(("public", "orders"), "public.orders")

    def schema(self, ref: TableRef) -> pa.Schema:
        return _SCHEMA

    def read(self, ref: TableRef, columns: Sequence[str], limits: SampleLimits) -> ReadResult:
        self.reads.append((tuple(columns), limits))
        wanted = limits.rows
        count = min(self.rows, wanted)
        table = pa.table({name: pa.nulls(count, _SCHEMA.field(name).type) for name in columns})
        partial = self.rows > wanted
        return ReadResult(table, count, partial, "rows" if partial else None)

    def close(self) -> None:
        return None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None


def test_the_fake_is_a_live_source() -> None:
    assert isinstance(_FakeSource(), LiveSource)


def test_table_wins_over_the_object_names() -> None:
    source = _FakeSource()

    load_dataset(source, object_name=("orders", "Orders"), table="sales.orders")

    assert source.resolved == [("sales.orders",)]


def test_without_table_the_object_names_are_tried_in_order() -> None:
    source = _FakeSource()

    loaded = load_dataset(source, object_name=("orders", "", "Orders"))

    assert source.resolved == [("orders", "Orders")]
    assert loaded.location == "postgres://db.example:5432/shop/public.orders"
    assert loaded.kind == "postgres"


def test_schema_only_reads_no_rows() -> None:
    source = _FakeSource()

    loaded = load_dataset(source, object_name="orders", schema_only=True)

    assert loaded.schema_only
    assert loaded.schema == _SCHEMA
    assert loaded.table.num_rows == 0
    assert source.reads == []


@pytest.mark.parametrize(
    ("columns", "ignore_case", "read"),
    [
        (None, False, ("Id", "name")),
        (["id", "name", "missing"], False, ("name",)),
        (["id", "name", "NAME"], True, ("Id", "name")),
    ],
)
def test_only_existing_columns_are_read_in_catalog_spelling(
    columns: list[str] | None, ignore_case: bool, read: tuple[str, ...]
) -> None:
    source = _FakeSource()

    load_dataset(source, object_name="orders", columns=columns, ignore_case=ignore_case, limit=5)

    assert source.reads == [(read, SampleLimits(5, 60))]


@pytest.mark.parametrize(
    ("rows", "limit", "total", "partial", "stop", "requested"),
    [
        (3, None, 3, False, None, DEFAULT_ROWS),
        (DEFAULT_ROWS + 5, None, None, True, "rows", DEFAULT_ROWS),
    ]
    + [(3, 5, 3, False, None, 5), (20, 5, None, True, "rows", 5)],
)
def test_a_whole_read_records_the_row_count_and_a_partial_one_does_not(
    rows: int, limit: int | None, total: int | None, partial: bool, stop: str | None, requested: int
) -> None:
    source = _FakeSource(rows)

    loaded = load_dataset(source, object_name="orders", limit=limit)

    assert loaded.rows_total == total
    assert loaded.schema == _SCHEMA
    assert (loaded.partial, loaded.stop_reason, loaded.requested_limit) == (
        partial,
        stop,
        requested,
    )
    assert loaded.source == source.descriptor
    assert loaded.source_object == "public.orders"


def test_a_schema_only_live_dataset_names_its_source() -> None:
    source = _FakeSource()

    loaded = load_dataset(source, object_name="orders", schema_only=True)

    assert (loaded.partial, loaded.stop_reason, loaded.requested_limit) == (False, None, None)
    assert loaded.source == source.descriptor
    assert loaded.source_object == "public.orders"


class _ValueSource(_FakeSource):
    """A live table of one integer column ``id`` holding ``values``."""

    def __init__(self, values: list[int]) -> None:
        super().__init__(len(values))
        self.values = values

    def schema(self, ref: TableRef) -> pa.Schema:
        return pa.schema([pa.field("id", pa.int64())])

    def read(self, ref: TableRef, columns: Sequence[str], limits: SampleLimits) -> ReadResult:
        wanted = limits.rows
        rows = self.values[:wanted]
        partial = len(self.values) > wanted
        table = pa.table({"id": pa.array(rows, pa.int64())})
        return ReadResult(table, len(rows), partial, "rows" if partial else None)


def _live_contract() -> dict[str, Any]:
    return contract_doc(
        schema=[
            {
                "name": "orders",
                "properties": [{"name": "id", "logicalType": "integer", "unique": True}],
                "quality": [{"type": "library", "metric": "rowCount", "mustBeGreaterThan": 0}],
            }
        ]
    )


@pytest.mark.parametrize(
    ("values", "unique", "row_count"),
    [
        ([1, 2, 3, 4, 5, 6], "skipped", "skipped"),
        ([1, 2, 1, 4, 5, 6], "failed", "skipped"),
        ([1, 2, 3, 4], "passed", "passed"),
        ([1, 2, 3], "passed", "passed"),
    ],
    ids=["partial-clean", "partial-duplicate", "exactly-the-limit", "below-the-limit"],
)
def test_a_live_window_judges_whole_table_checks_by_whether_it_holds_the_table(
    values: list[int], unique: str, row_count: str
) -> None:
    report = run_test(_live_contract(), _ValueSource(values), options=TestOptions(limit=4))

    statuses = {check.rule: check for check in report.checks}
    assert statuses["unique"].status == unique
    assert statuses["quality"].status == row_count
    assert report.dataset.rows_tested == min(len(values), 4)
    if unique == "failed":
        assert str(statuses["unique"].message).endswith("in the first 4 rows")
    if unique == "skipped":
        assert statuses["unique"].skipped_reason == WHOLE_TABLE_REASON
        assert statuses["quality"].skipped_reason == WHOLE_TABLE_REASON


_SOURCE_INFO = SourceInfo(
    kind="postgres",
    host="db.example",
    port=5432,
    database="shop",
    schema_name=None,
    object="public.orders",
    auth="none",
    tls="test",
)


def test_a_partial_live_read_reports_its_window_and_the_unevaluated_checks() -> None:
    report = run_test(
        _live_contract(), _ValueSource([1, 2, 3, 4, 5, 6]), options=TestOptions(limit=4)
    )

    dataset = report.dataset
    assert dataset.sampling == "first-N (not random)"
    assert (dataset.rows_tested, dataset.requested_limit, dataset.stop_reason) == (4, 4, "rows")
    assert dataset.partial is True
    assert dataset.whole_table_not_evaluated == 2
    assert dataset.source == _SOURCE_INFO
    assert dataset.rows_total is None
    body = json.loads(json_out.report_to_json(report))
    committed = json.loads(json_out.SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema_errors(body, committed) == []
    assert body["dataset"]["source"]["object"] == "public.orders"


def test_a_live_read_that_holds_the_table_evaluates_everything() -> None:
    report = run_test(_live_contract(), _ValueSource([1, 2, 3]))

    dataset = report.dataset
    assert (dataset.partial, dataset.whole_table_not_evaluated) == (False, 0)
    assert (dataset.stop_reason, dataset.requested_limit) == (None, DEFAULT_ROWS)
    assert "stop_reason" not in json.loads(json_out.report_to_json(report))["dataset"]


def test_a_found_duplicate_is_not_counted_as_unevaluated() -> None:
    report = run_test(_live_contract(), _ValueSource([1, 1, 3, 4, 5]), options=TestOptions(limit=4))

    assert report.dataset.whole_table_not_evaluated == 1


def test_a_schema_only_live_run_names_the_source_but_no_window() -> None:
    report = run_test(_live_contract(), _ValueSource([1, 2]), options=TestOptions(schema_only=True))

    dataset = report.dataset
    assert dataset.source == _SOURCE_INFO
    assert dataset.sampling is None
    assert dataset.partial is None
    assert dataset.whole_table_not_evaluated is None
    assert dataset.requested_limit is None


class _ReversedSource(_FakeSource):
    """A live table whose catalog lists ``b`` before ``a``, the reverse of the contract."""

    def schema(self, ref: TableRef) -> pa.Schema:
        return pa.schema([pa.field("b", pa.int64()), pa.field("a", pa.int64())])

    def read(self, ref: TableRef, columns: Sequence[str], limits: SampleLimits) -> ReadResult:
        table = pa.table({name: pa.array([1, 2], pa.int64()) for name in columns})
        return ReadResult(table, 2, False, None)


def test_checks_keep_the_contract_order_whatever_the_catalog_order() -> None:
    contract = contract_doc(
        schema=[
            {
                "name": "orders",
                "properties": [
                    {"name": "a", "logicalType": "integer", "required": True},
                    {"name": "b", "logicalType": "integer", "required": True},
                ],
            }
        ]
    )

    report = run_test(contract, _ReversedSource())

    columns = [check.column for check in report.checks if check.column is not None]
    assert columns.index("a") < columns.index("b")
    assert columns == sorted(columns)


def test_random_sampling_of_a_live_source_is_a_usage_error() -> None:
    source = _ValueSource([1, 2, 3])

    with pytest.raises(UsageError, match="random sampling .* is not available for live sources"):
        run_test(_live_contract(), source, options=TestOptions(sample=0.5))


def test_format_with_a_live_source_is_a_usage_error() -> None:
    with pytest.raises(UsageError, match="--format applies to files"):
        load_dataset(_FakeSource(), format="csv")


@pytest.mark.parametrize("table", ["", "   "])
def test_an_empty_table_is_a_usage_error_naming_the_option(table: str) -> None:
    source = _FakeSource()
    with pytest.raises(UsageError, match="--table is empty"):
        load_dataset(source, table=table)
    assert source.resolved == []


def test_table_without_a_live_source_is_a_usage_error() -> None:
    with pytest.raises(UsageError, match="--table applies to a live source"):
        load_dataset(pa.table({"a": [1]}), table="orders")


@pytest.mark.parametrize(
    ("parts", "text", "arrow"),
    [
        (("int2", "N", "b", -1, None, -1), "smallint", pa.int16()),
        (("int8", "N", "b", -1, None, -1), "bigint", pa.int64()),
        (("float4", "N", "b", -1, None, -1), "real", pa.float32()),
        (("float8", "N", "b", -1, None, -1), "double precision", pa.float64()),
        (
            ("numeric", "N", "b", (12 << 16 | 2) + 4, None, -1),
            "numeric(12,2)",
            pa.decimal128(12, 2),
        ),
        (("varchar", "S", "b", 44, None, -1), "varchar(40)", pa.string()),
        (("bpchar", "S", "b", 7, None, -1), "char(3)", pa.string()),
        (("timestamptz", "D", "b", 3, None, -1), "timestamptz(3)", pa.timestamp("us", tz="UTC")),
        (("timestamp", "D", "b", -1, None, -1), "timestamp", pa.timestamp("us")),
        (("_int4", "A", "b", -1, "int4", -1), "integer[]", pa.list_(pa.int32())),
        (
            ("money_d", "N", "d", -1, "numeric", (10 << 16 | 3) + 4),
            "numeric(10,3)",
            pa.decimal128(10, 3),
        ),
        (("bool", "B", "b", -1, None, -1), "boolean", pa.bool_()),
    ],
)
def test_postgres_catalog_types_map_to_arrow(
    parts: tuple[str, str, str, int, str | None, int], text: str, arrow: pa.DataType
) -> None:
    assert typemap.postgres_type_text(*parts) == text
    assert typemap.map_type("postgres", text, False, name="c") == pa.field(
        "c", arrow, nullable=False
    )


@pytest.mark.parametrize("native", ["jsonb", "geometry(Point)", "numeric(5,-2)", "("])
def test_an_unmapped_type_names_the_column(native: str) -> None:
    with pytest.raises(DataLoadError, match="'doc'"):
        typemap.map_type("postgres", native, True, name="doc")


def test_the_timeout_reaches_the_read_with_the_limit() -> None:
    source = _FakeSource()

    load_dataset(source, object_name="orders", limit=7, timeout=5)

    assert source.reads[0][1] == SampleLimits(7, 5)


def test_the_live_defaults_reach_the_read() -> None:
    source = _FakeSource()

    load_dataset(source, object_name="orders")

    assert source.reads[0][1] == SampleLimits(DEFAULT_ROWS, 60)


@pytest.mark.parametrize(
    ("limit", "timeout", "option"),
    [(1_000_001, None, "--limit"), (None, 601, "--timeout"), (None, 0, "--timeout")],
)
def test_a_live_bound_out_of_range_is_refused_before_any_catalog_read(
    limit: int | None, timeout: int | None, option: str
) -> None:
    source = _FakeSource()

    with pytest.raises(UsageError, match=option):
        load_dataset(source, object_name="orders", limit=limit, timeout=timeout)
    with pytest.raises(UsageError, match=option):
        run_test(_live_contract(), source, options=TestOptions(limit=limit, timeout=timeout))

    assert source.resolved == []


def test_a_timeout_for_a_file_or_a_frame_is_a_usage_error(tmp_path: Any) -> None:
    table = pa.table({"Id": pa.array([1], pa.int32())})
    path = tmp_path / "t.csv"
    path.write_text("Id\n1\n", encoding="utf-8")

    with pytest.raises(UsageError, match="--timeout applies to a live source"):
        load_dataset(str(path), timeout=5)
    with pytest.raises(UsageError, match="--timeout applies to a live source"):
        run_test(_live_contract(), table, options=TestOptions(timeout=5))


def test_a_file_limit_keeps_no_ceiling(tmp_path: Any) -> None:
    path = tmp_path / "t.csv"
    path.write_text("Id\n1\n2\n", encoding="utf-8")

    loaded = load_dataset(str(path), limit=5_000_000)

    assert loaded.table.num_rows == 2
