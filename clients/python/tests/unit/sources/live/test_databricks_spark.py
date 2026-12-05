"""The in-runtime Databricks path without a workspace: the active Spark session, faked.

``support.live_databricks.install_spark`` puts a fake ``pyspark.sql`` into ``sys.modules`` whose
``SparkSession.getActiveSession()`` returns a ``FakeSparkSession``. The fake lists tables through
its catalog API, hands out a ``StructType`` with ``jsonValue()``, accepts only gate-checked
sample statements in ``sql()`` and records what the source asked of it.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
import yaml
from support.auth import run_main
from support.drivers import require_driver

from contractum.errors import SourceError, UsageError
from contractum.sources import load_dataset
from contractum.sources.live import SampleLimits, TableRef, connect, typemap
from contractum.sources.live.spec import parse_source

require_driver("databricks.sql")
require_driver("sqlglot")

from support.live_databricks import (  # noqa: E402
    FakeColumn,
    FakeSparkSession,
    FakeSparkTable,
    FakeTable,
    block_spark,
    install_spark,
)

from contractum.sources.live import databricks as dbx  # noqa: E402
from contractum.sources.live import databricks_spark as dbs  # noqa: E402

URL = "databricks:///main/sales"
_ORDERS = FakeTable("main", "sales", "orders")
PROJECT = Path(__file__).resolve().parents[4]


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> Callable[..., FakeSparkSession]:
    """Pretend to run on a Databricks cluster with an active session over ``tables``."""

    def start(*tables: FakeTable, **options: Any) -> FakeSparkSession:
        monkeypatch.setenv(dbs.RUNTIME_VARIABLE, "17.3")
        session = FakeSparkSession(list(tables), **options)
        install_spark(monkeypatch, session)
        return session

    return start


@pytest.fixture(autouse=True)
def _outside_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(dbs.RUNTIME_VARIABLE, raising=False)


def _open(url: str = URL) -> dbs.SparkSource:
    source = dbs.open_spark(parse_source(url))
    source.open()
    return source


# --- detection ----------------------------------------------------------------------------------


def test_the_runtime_variable_means_a_databricks_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    block_spark(monkeypatch)
    monkeypatch.setenv(dbs.RUNTIME_VARIABLE, "16.4")

    assert dbs.in_databricks_runtime()


def test_an_active_session_without_the_variable_means_a_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_spark(monkeypatch, FakeSparkSession([]))

    assert dbs.in_databricks_runtime()


def test_neither_the_variable_nor_a_session_is_no_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_spark(monkeypatch, None)
    assert not dbs.in_databricks_runtime()
    block_spark(monkeypatch)
    assert not dbs.in_databricks_runtime()


def test_outside_a_runtime_a_source_without_a_host_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    block_spark(monkeypatch)

    with pytest.raises(UsageError) as raised:
        connect(URL)

    assert "not a Databricks runtime" in str(raised.value)
    assert "databricks://HOST/CATALOG/SCHEMA" in str(raised.value.hint)


def test_the_registry_opens_the_spark_source_inside_a_runtime(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    runtime(_ORDERS)

    with connect(URL) as source:
        assert isinstance(source, dbs.SparkSource)
        assert source.descriptor.host == ""
        assert source.descriptor.auth == "spark-session"


def test_without_an_active_session_the_runtime_requirement_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(dbs.RUNTIME_VARIABLE, "17.3")
    install_spark(monkeypatch, None)
    source = dbs.open_spark(parse_source(URL))

    with pytest.raises(SourceError) as raised:
        source.open()

    assert raised.value.code == "connect"
    assert "no active Spark session" in str(raised.value)
    assert "Databricks notebook or job" in str(raised.value.hint)


def test_a_spark_source_needs_no_credentials(
    runtime: Callable[..., FakeSparkSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("CONTRACTUM_SOURCE_TOKEN", "CONTRACTUM_SOURCE_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    runtime(_ORDERS)

    assert _open().resolve(["orders"]).display == "sales.orders"


def test_a_spark_adapter_needs_a_catalog() -> None:
    import dataclasses

    spec = dataclasses.replace(parse_source(URL), catalog=None)

    with pytest.raises(UsageError, match="catalog"):
        dbs.SparkAdapter(spec)


# --- catalog reads ------------------------------------------------------------------------------


def test_a_name_resolves_through_the_catalog_api_without_sql(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    session = runtime(_ORDERS, FakeTable("main", "sales", "returns"))

    ref = _open().resolve(["ORDERS"])

    assert ref == TableRef(("sales", "orders"), "sales.orders")
    assert session.listed == ["`main`.`sales`"]
    assert session.statements == []


def test_the_schema_comes_from_the_table_struct_type_with_nullability(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    session = runtime(_ORDERS)
    source = _open()

    loaded = load_dataset(source, table="orders", schema_only=True)

    schema = loaded.schema
    assert schema.field("id").type == pa.int64()
    assert not schema.field("id").nullable
    assert schema.field("amount").type == pa.decimal128(12, 2)
    assert schema.field("created").type == pa.timestamp("us", tz="UTC")
    assert not schema.field("address").type.field("city").nullable
    assert session.opened == ["`main`.`sales`.`orders`"]
    assert session.statements == []
    assert session.collected == []
    assert loaded.location == "databricks:///main/sales.orders"
    assert loaded.source is not None
    assert loaded.source.columns_from == "Spark table schema"


def test_a_sample_is_one_gate_checked_statement_collected_with_to_arrow(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    session = runtime(_ORDERS)
    source = _open()
    ref = source.resolve(["orders"])

    result = source.read(ref, ["id", "amount", "tags"], SampleLimits(2, 10))

    assert session.statements == [
        "SELECT `id`, `amount`, `tags` FROM `main`.`sales`.`orders` LIMIT 3"
    ]
    assert session.collected == ["toArrow"]
    assert (result.rows_read, result.partial, result.stop_reason) == (2, True, "rows")
    assert result.table.column("amount").type == pa.decimal128(12, 2)


def test_a_session_without_to_arrow_collects_through_pandas(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    pytest.importorskip("pandas")
    session = runtime(_ORDERS, arrow=False)
    source = _open()

    result = source.read(source.resolve(["orders"]), ["id", "amount"], SampleLimits(10, 10))

    assert session.collected == ["toPandas"]
    assert result.rows_read == 3
    assert not result.partial
    assert result.table.column("id").to_pylist() == [1, 2, 3]


def test_temporary_views_are_not_tables_of_the_schema(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    session = runtime(_ORDERS)
    session.temporary.append(FakeSparkTable("orders_tmp", "", [], isTemporary=True))

    source = _open()
    with pytest.raises(SourceError) as raised:
        source.resolve(["orders_tmp"])

    assert raised.value.code == "not-found"


def test_a_table_without_a_schema_in_the_name_or_source_is_refused(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    session = runtime(_ORDERS)
    source = _open("databricks:///main")

    with pytest.raises(UsageError, match="name the schema"):
        source.resolve(["orders"])
    assert source.resolve(["sales.orders"]).display == "sales.orders"
    assert session.listed == ["`main`.`sales`"]


def test_a_three_part_name_must_name_the_source_catalog(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    runtime(_ORDERS)
    source = _open()

    assert source.resolve(["main.sales.orders"]).display == "sales.orders"
    with pytest.raises(UsageError, match="another database"):
        source.resolve(["other.sales.orders"])


def test_a_listing_error_is_a_cleaned_source_error(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    runtime(_ORDERS)

    source = _open()
    with pytest.raises(SourceError) as raised:
        source.resolve(["missing.orders"])

    assert raised.value.code == "not-found"


def test_a_table_with_no_readable_fields_is_read_access(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    runtime(FakeTable("main", "sales", "orders", columns=(), rows={}))
    source = _open()

    ref = source.resolve(["orders"])
    with pytest.raises(SourceError) as raised:
        source.schema(ref)

    assert raised.value.code == "read-access"


def test_a_hostile_catalog_name_stays_one_quoted_part() -> None:
    assert dbs.qualified("ma`in", "s") == "`ma``in`.`s`"


def test_the_spark_cursor_takes_no_parameters() -> None:
    cursor = dbs.SparkCursor(FakeSparkSession([]))

    with pytest.raises(SourceError, match="no parameters"):
        cursor.execute("SELECT 1", ("x",))


# --- the deadline -------------------------------------------------------------------------------


def test_the_deadline_interrupts_only_the_source_s_own_tag(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    session = runtime(_ORDERS)
    session.stuck = True
    source = _open()
    ref = source.resolve(["orders"])

    with pytest.raises(SourceError) as raised:
        source.read(ref, ["id"], SampleLimits(5, 1))

    assert raised.value.code == "timeout"
    (added,) = [tag for action, tag in session.tag_log if action == "add"]
    assert session.interrupts == [f"tag:{added}"]
    assert ("remove", added) in session.tag_log


def test_without_tags_the_deadline_interrupts_the_session(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    session = runtime(_ORDERS, tags=False)
    session.stuck = True
    source = _open()
    ref = source.resolve(["orders"])

    with pytest.raises(SourceError) as raised:
        source.read(ref, ["id"], SampleLimits(5, 1))

    assert raised.value.code == "timeout"
    assert session.interrupts == ["all"]


def test_a_session_that_cannot_be_interrupted_is_left_alone(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    session = runtime(_ORDERS, tags=False, interrupt=False)
    source = _open()
    adapter = source._adapter
    adapter._begin(session)

    adapter.cancel()

    adapter._end(session)
    assert session.interrupts == []


def test_a_cancel_outside_a_collect_does_nothing(runtime: Callable[..., FakeSparkSession]) -> None:
    session = runtime(_ORDERS)
    source = _open()

    source._adapter.cancel()

    assert session.interrupts == []
    result = source.read(source.resolve(["orders"]), ["id"], SampleLimits(10, 10))
    assert result.rows_read == 3


def test_a_cancelled_collect_error_is_a_timeout(runtime: Callable[..., FakeSparkSession]) -> None:
    session = runtime(_ORDERS)
    session.collect_error = RuntimeError("[OPERATION_CANCELED] Operation has been cancelled.")
    source = _open()

    ref = source.resolve(["orders"])
    limits = SampleLimits(10, 10)
    with pytest.raises(SourceError) as raised:
        source.read(ref, ["id"], limits)

    assert raised.value.code == "timeout"


def test_another_collect_error_is_a_refused_read(runtime: Callable[..., FakeSparkSession]) -> None:
    session = runtime(_ORDERS)
    session.collect_error = RuntimeError("[INSUFFICIENT_PERMISSIONS] no SELECT on orders")
    source = _open()

    ref = source.resolve(["orders"])
    limits = SampleLimits(10, 10)
    with pytest.raises(SourceError) as raised:
        source.read(ref, ["id"], limits)

    assert raised.value.code == "refused-statement"
    assert "INSUFFICIENT_PERMISSIONS" in str(raised.value)


def test_a_sample_before_the_session_opens_is_refused() -> None:
    adapter = dbs.SparkAdapter(parse_source(URL))

    ref = TableRef(("sales", "orders"), "sales.orders")
    rows = adapter.sample(ref, [], 1)
    with pytest.raises(UsageError, match="not open"):
        next(rows)


# --- the connection check and closing ----------------------------------------------------------


def test_the_connection_check_names_the_active_session(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    runtime(_ORDERS, FakeTable("main", "sales", "returns"))

    result = dbs.open_spark(parse_source(URL)).probe()

    assert result.ok
    assert [stage.detail for stage in result.stages] == [
        "active session",
        "active session",
        "2 tables or views in schema sales",
    ]


def test_closing_never_stops_the_session(runtime: Callable[..., FakeSparkSession]) -> None:
    session = runtime(_ORDERS)
    source = _open()

    source.close()

    assert not hasattr(session, "stopped")
    assert source._adapter._spark is None
    assert repr(source._adapter) == "SparkAdapter('main')"
    assert source._adapter.notice_before_sample() is None
    assert source._adapter.classify_connect_error(RuntimeError()) == "connect"
    assert "Unity Catalog" in source._adapter.sign_in_hint()


# --- types --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("spark", "arrow"),
    [
        ("long", pa.int64()),
        ("integer", pa.int32()),
        ("short", pa.int16()),
        ("byte", pa.int8()),
        ("decimal(12,2)", pa.decimal128(12, 2)),
        ("decimal(20,0)", pa.decimal128(20, 0)),
        ("string", pa.string()),
        ("boolean", pa.bool_()),
        ("double", pa.float64()),
        ("float", pa.float32()),
        ("date", pa.date32()),
        ("binary", pa.binary()),
        ("timestamp", pa.timestamp("us", tz="UTC")),
        ("timestamp_ntz", pa.timestamp("us")),
        (
            {"type": "array", "elementType": "integer", "containsNull": False},
            pa.list_(pa.field("element", pa.int32(), nullable=False)),
        ),
        (
            {"type": "array", "elementType": "decimal(5,1)", "containsNull": True},
            pa.list_(pa.field("element", pa.decimal128(5, 1))),
        ),
        (
            {"type": "map", "keyType": "string", "valueType": "long", "valueContainsNull": True},
            pa.map_(pa.string(), pa.int64()),
        ),
        (
            {
                "type": "struct",
                "fields": [
                    {"name": "a", "type": "char(3)", "nullable": False, "metadata": {}},
                    {"name": "b", "type": "string collate UTF8_LCASE", "nullable": True},
                    {"name": "c", "type": "varchar(5)", "nullable": True},
                ],
            },
            pa.struct(
                [
                    pa.field("a", pa.string(), nullable=False),
                    pa.field("b", pa.string()),
                    pa.field("c", pa.string()),
                ]
            ),
        ),
    ],
)
def test_spark_types_map_like_the_databricks_catalog(spark: object, arrow: pa.DataType) -> None:
    mapping = dbs.spark_mapping(spark)

    assert mapping.comparable
    assert mapping.arrow == arrow


@pytest.mark.parametrize(
    "spark",
    [
        "variant",
        "interval day to second",
        "void",
        {"type": "udt", "class": "x.Y", "sqlType": "string"},
        {"type": "struct", "fields": "a"},
        {"type": "struct", "fields": ["a"]},
        7,
    ],
)
def test_spark_types_without_a_mapping_are_not_comparable(spark: object) -> None:
    field = dbs.spark_mapping(spark).field("x", True, "databricks")

    assert not typemap.readable(field)


def test_a_type_nested_deeper_than_the_limit_is_not_comparable() -> None:
    deep: object = "long"
    for _ in range(typemap.MAX_DEPTH + 3):
        deep = {"type": "array", "elementType": deep, "containsNull": True}

    assert not dbs.spark_mapping(deep).comparable


def test_a_field_without_a_name_is_refused() -> None:
    with pytest.raises(SourceError, match="without a name"):
        dbs._field({"type": "long"})


def test_a_field_with_an_odd_nullable_flag_is_read_as_nullable() -> None:
    assert dbs._field({"name": "x", "type": "long", "nullable": "no"}).nullable


def test_a_table_entry_without_a_namespace_keeps_the_asked_schema() -> None:
    assert dbs._schema_of(FakeSparkTable("t", "main", []), "sales") == "sales"


# --- the CLI end to end -------------------------------------------------------------------------


def _contract(tmp_path: Path) -> Path:
    document = {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": "payments.orders",
        "name": "Orders",
        "version": "1.0.0",
        "status": "active",
        "schema": [
            {
                "name": "orders",
                "physicalName": "sales.orders",
                "logicalType": "object",
                "properties": [{"name": "id", "logicalType": "integer", "required": True}],
            }
        ],
    }
    path = tmp_path / "orders.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def test_contractum_test_reads_the_session_in_a_notebook(
    runtime: Callable[..., FakeSparkSession],
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    runtime(_ORDERS)
    report = tmp_path / "report.json"
    argv = ["test", "--source", URL, "--contract-file", str(_contract(tmp_path))]

    outcome = run_main([*argv, f"--json={report}"], capsys=capfd, monkeypatch=monkeypatch)

    assert outcome.code == 0, outcome.output
    source = json.loads(report.read_text(encoding="utf-8"))["dataset"]["source"]
    assert source["host"] is None
    assert (source["kind"], source["auth"], source["database"]) == (
        "databricks",
        "spark-session",
        "main",
    )
    assert source["columns_from"] == "Spark table schema"


# --- no pyspark outside the Spark path ----------------------------------------------------------


def test_pyspark_is_never_imported_outside_the_spark_path(tmp_path: Path) -> None:
    trap = tmp_path / "trap" / "pyspark"
    trap.mkdir(parents=True)
    (trap / "__init__.py").write_text("raise AssertionError('pyspark was imported')\n")
    code = textwrap.dedent(
        """
        import os, sys
        sys.path.insert(0, os.path.join(sys.argv[1], "tests"))
        import contractum, contractum.cli, contractum.sources
        from contractum.sources.live import SampleLimits, databricks
        from contractum.sources.live.spec import parse_source
        from support.live_databricks import FakeTable, FakeWorkspace
        os.environ["CONTRACTUM_SOURCE_TOKEN"] = "t"
        os.environ["CONTRACTUM_KEYRING"] = "0"
        fake = FakeWorkspace([FakeTable("main", "sales", "orders")])
        url = "databricks://h.example/main/sales?http_path=/sql/1.0/warehouses/a1"
        source = databricks.DatabricksSource(
            parse_source(url), connect=fake.connect, notice=lambda _: None
        )
        ref = source.resolve(["orders"])
        source.read(ref, ["id"], SampleLimits(5, 10))
        print("pyspark" in sys.modules)
        """
    )
    env = {"PYTHONPATH": str(trap.parent), "PATH": "/usr/bin:/bin"}
    done = subprocess.run(
        [sys.executable, "-c", code, str(PROJECT)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "False"
    assert dbx.DIALECT == dbs.DIALECT


def test_an_operation_error_naming_a_cancel_counts_as_cancelled() -> None:
    adapter = dbs.SparkAdapter(parse_source(URL))

    assert adapter.is_cancelled(RuntimeError("[OPERATION_CANCELED] stopped"))
    assert not adapter.is_cancelled(RuntimeError("[TABLE_OR_VIEW_NOT_FOUND] x"))


def test_a_collect_that_returns_after_an_interrupt_is_still_a_cancel(
    runtime: Callable[..., FakeSparkSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    session = runtime(_ORDERS)
    source = _open()
    ref = source.resolve(["orders"])
    adapter = source._adapter
    real = dbs._collect

    def interrupted(frame: Any) -> pa.Table:
        adapter.cancel()  # the deadline fires while the rows arrive
        return real(frame)

    monkeypatch.setattr(dbs, "_collect", interrupted)

    with pytest.raises(SourceError) as raised:
        source.read(ref, ["id"], SampleLimits(10, 10))

    assert raised.value.code == "timeout"
    assert session.interrupts


# --- catalog export -----------------------------------------------------------------------------


def test_the_spark_catalog_export_reads_schema_fields_and_comments_with_no_sql(
    runtime: Callable[..., FakeSparkSession],
) -> None:
    commented = (
        FakeColumn("id", {"name": "bigint"}, "bigint", "long", pa.int64(), False, "Order key"),
        FakeColumn(
            "amount",
            {"name": "decimal", "precision": 12, "scale": 2},
            "decimal(12,2)",
            "decimal(12,2)",
            pa.decimal128(12, 2),
        ),
    )
    session = runtime(
        FakeTable("main", "sales", "orders", commented),
        FakeTable("main", "sales", "=cmd|'/c calc'!A1", commented),
    )
    source = _open()

    columns = source.catalog(None)

    assert [(c.table, c.name, c.type, c.nullable, c.comment) for c in columns] == [
        ("=cmd|'/c calc'!A1", "id", "bigint", False, "Order key"),
        ("=cmd|'/c calc'!A1", "amount", "decimal(12,2)", True, None),
        ("orders", "id", "bigint", False, "Order key"),
        ("orders", "amount", "decimal(12,2)", True, None),
    ]
    assert session.statements == []
    assert session.collected == []


def test_a_spark_catalog_export_needs_a_schema(runtime: Callable[..., FakeSparkSession]) -> None:
    runtime(_ORDERS)
    source = _open("databricks:///main")

    with pytest.raises(UsageError) as caught:
        source.catalog(None)
    assert "--schema" in (caught.value.hint or "")
