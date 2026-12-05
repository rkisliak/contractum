"""The Databricks SQL adapter without a workspace: sign-in, catalog reads, the sample, errors.

``DatabricksSource`` gets the driver-faithful fake of ``support.live_databricks`` through its
``connect`` factory. The fake records every statement with its named parameters, answers only
statements the gate's Databricks templates accept, raises the connector's real exception classes
and hands rows over as Arrow tables, so the recorded statements are the full list of what the
adapter would send.
"""

from __future__ import annotations

import json
import logging
import os
import traceback
from collections.abc import Callable
from typing import Any

import pyarrow as pa
import pytest
from support.drivers import require_driver

from contractum.errors import ExtraNotInstalledError, SourceError, UsageError
from contractum.sources import load_dataset
from contractum.sources.live import CONNECTORS, SampleLimits, TableRef, connect
from contractum.sources.live.credentials import SecretValues
from contractum.sources.live.spec import parse_source

require_driver("databricks.sql")
require_driver("databricks.sdk")
require_driver("sqlglot")

from databricks.sql import exc  # noqa: E402  (needs the databricks extra)
from support.live_databricks import (  # noqa: E402
    FakeColumn,
    FakeDatabricksConnection,
    FakeTable,
    FakeWorkspace,
    max_retry_error,
)

from contractum.sources.live import databricks as dbx  # noqa: E402

PAT_CANARY = "dbx-pat-canary-Hk3Rw8Zq1"
M2M_CANARY = "dbx-m2m-canary-Pv6Ty2Ln4"
HOST = "adb-1234567890123456.7.azuredatabricks.net"
HTTP_PATH = "/sql/1.0/warehouses/abc123def456"
URL = f"databricks://{HOST}/main/sales?http_path={HTTP_PATH}"
_ORDERS = FakeTable("main", "sales", "orders")
_TABLES_IN_SCHEMA = dbx.tables_text("main", True)
_DESCRIBE = "DESCRIBE TABLE EXTENDED `main`.`sales`.`orders` AS JSON"


@pytest.fixture(autouse=True)
def _token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTRACTUM_KEYRING", "0")
    monkeypatch.setenv("CONTRACTUM_SOURCE_TOKEN", PAT_CANARY)
    monkeypatch.delenv("CONTRACTUM_SOURCE_CLIENT_SECRET", raising=False)


Opened = tuple[Any, FakeDatabricksConnection, list[str]]


@pytest.fixture
def open_source() -> Callable[..., Opened]:
    """Open a DatabricksSource on a fake workspace; return it, its connection and its notices."""

    def open_(*tables: FakeTable, url: str = URL, **workspace: Any) -> Opened:
        fake = FakeWorkspace(list(tables), **workspace)
        notices: list[str] = []
        source = dbx.DatabricksSource(
            parse_source(url), connect=fake.connect, notice=notices.append
        )
        assert fake.connections == []  # the connection opens on first use
        source.open()
        return source, fake.connections[0], notices

    return open_


def _sent(conn: FakeDatabricksConnection) -> list[str]:
    return [text for text, _ in conn.statements]


# --- sign-in keywords ---------------------------------------------------------------------------


def test_a_token_sign_in_passes_explicit_keywords_only() -> None:
    kwargs = dbx.connect_kwargs(parse_source(URL + "&auth=pat"), SecretValues(token=PAT_CANARY))

    assert kwargs == {
        "server_hostname": HOST,
        "http_path": HTTP_PATH,
        "access_token": PAT_CANARY,
        "session_configuration": {"STATEMENT_TIMEOUT": "600"},
        "enable_telemetry": False,
        "_socket_timeout": 60,
        "_retry_stop_after_attempts_count": 5,
        "_retry_stop_after_attempts_duration": 60.0,
        "_retry_delay_max": 5.0,
    }


def test_a_service_principal_passes_a_provider_and_no_token() -> None:
    spec = parse_source(URL + "&client_id=app-1")

    kwargs = dbx.connect_kwargs(_with_auth(spec, "m2m"), SecretValues(client_secret=M2M_CANARY))

    assert "access_token" not in kwargs
    assert callable(kwargs["credentials_provider"])
    assert M2M_CANARY not in repr(kwargs)


def _with_auth(spec: Any, auth: str) -> Any:
    import dataclasses

    return dataclasses.replace(spec, auth=auth)


def test_a_client_id_alone_means_a_service_principal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_CLIENT_SECRET", M2M_CANARY)
    seen: list[dict[str, Any]] = []
    fake = FakeWorkspace([_ORDERS])

    def accept(**kwargs: Any) -> FakeDatabricksConnection:
        seen.append(kwargs)
        return fake.connect(**kwargs)

    source = dbx.DatabricksSource(
        parse_source(URL + "&client_id=app-1"), connect=accept, notice=lambda _: None
    )
    source.open()

    assert source.descriptor.auth == "m2m"
    assert "credentials_provider" in seen[0]
    assert "access_token" not in seen[0]


@pytest.mark.parametrize(
    ("url", "secret", "message"),
    [
        (URL, None, "needs a personal access token"),
        (URL + "&auth=m2m&client_id=app-1", None, "needs the OAuth secret"),
        (URL + "&auth=m2m", M2M_CANARY, "needs client_id"),
        (URL + "&auth=pat&client_id=app-1", None, "takes no client_id"),
        (f"databricks://{HOST}/main/sales", None, "needs http_path"),
    ],
)
def test_an_incomplete_sign_in_is_refused_before_connecting(
    monkeypatch: pytest.MonkeyPatch, url: str, secret: str | None, message: str
) -> None:
    monkeypatch.delenv("CONTRACTUM_SOURCE_TOKEN")
    if secret is not None:
        monkeypatch.setenv("CONTRACTUM_SOURCE_CLIENT_SECRET", secret)
    fake = FakeWorkspace([_ORDERS])

    with pytest.raises(UsageError, match=message):
        dbx.DatabricksSource(parse_source(url), connect=fake.connect)

    assert fake.connections == []


def test_a_missing_token_names_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONTRACTUM_SOURCE_TOKEN")

    with pytest.raises(UsageError) as raised:
        dbx.DatabricksSource(parse_source(URL))

    assert "CONTRACTUM_SOURCE_TOKEN" in str(raised.value.hint)


def test_a_spec_without_a_host_or_catalog_is_refused() -> None:
    import dataclasses

    spec = dataclasses.replace(parse_source(URL), host=None)

    with pytest.raises(UsageError, match="workspace host"):
        dbx.DatabricksAdapter(spec)


def test_the_descriptor_holds_no_secret(open_source: Callable[..., Opened]) -> None:
    source, _, _ = open_source(_ORDERS)

    text = repr(source.descriptor) + repr(source._adapter)

    assert PAT_CANARY not in text
    assert source.descriptor.host == HOST
    assert source.descriptor.database == "main"
    assert source.descriptor.port is None


def test_the_registry_opens_a_databricks_url(monkeypatch: pytest.MonkeyPatch) -> None:
    import databricks.sql

    fake = FakeWorkspace([_ORDERS])
    monkeypatch.setattr(databricks.sql, "connect", fake.connect)

    assert CONNECTORS["databricks"] == "contractum.sources.live.databricks:open_databricks"
    with connect(URL) as source:
        assert isinstance(source, dbx.DatabricksSource)
        assert source.resolve(["orders"]).display == "sales.orders"


@pytest.mark.parametrize("module", ["databricks.sql", "databricks.sdk.core"])
def test_without_the_extra_the_message_names_it(
    monkeypatch: pytest.MonkeyPatch, module: str
) -> None:
    import sys

    monkeypatch.setenv("CONTRACTUM_SOURCE_CLIENT_SECRET", M2M_CANARY)
    monkeypatch.setitem(sys.modules, module, None)

    with pytest.raises(ExtraNotInstalledError, match="databricks"):
        dbx.DatabricksSource(parse_source(URL + "&client_id=app-1"))


# --- the compute notice -------------------------------------------------------------------------


def test_one_notice_names_the_warehouse_before_any_statement(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, notices = open_source(_ORDERS)

    assert notices == [
        "Databricks: every statement runs on SQL warehouse abc123def456; if it is stopped, it "
        "starts, and Databricks may bill for it"
    ]
    assert conn.statements == []
    ref = source.resolve(["orders"])
    source.read(ref, ["id"], SampleLimits(5, 10))
    assert len(notices) == 1


@pytest.mark.parametrize(
    ("path", "named"),
    [
        ("/sql/1.0/warehouses/abc123", "SQL warehouse abc123"),
        ("/sql/1.0/endpoints/abc123", "SQL warehouse abc123"),
        ("/sql/protocolv1/o/1234567890/0123-456789-abcdef12", "cluster 0123-456789-abcdef12"),
        ("/custom/path", "the compute at /custom/path"),
    ],
)
def test_the_notice_names_the_compute(path: str, named: str) -> None:
    assert f"runs on {named};" in dbx.compute_notice(path)


# --- catalog reads ------------------------------------------------------------------------------


def test_a_contract_name_resolves_through_the_information_schema(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS, FakeTable("main", "sales", "returns"))

    ref = source.resolve(["ORDERS"])

    assert ref == TableRef(("sales", "orders"), "sales.orders")
    assert conn.statements == [(_TABLES_IN_SCHEMA, {"schema": "sales"})]


def test_schema_only_sends_the_table_list_and_describe_as_json(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS)

    loaded = load_dataset(source, table="orders", schema_only=True)

    assert _sent(conn) == [_TABLES_IN_SCHEMA, _DESCRIBE]
    assert loaded.table.num_rows == 0
    schema = loaded.schema
    assert schema.field("id").type == pa.int64()
    assert not schema.field("id").nullable
    assert schema.field("amount").type == pa.decimal128(12, 2)
    assert schema.field("created").type == pa.timestamp("us", tz="UTC")
    city = schema.field("address").type.field("city")
    assert not city.nullable
    assert loaded.source is not None
    assert loaded.source.columns_from == dbx.COLUMNS_FROM_JSON


def test_a_failing_describe_falls_back_to_the_information_schema(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS, describe_json=False)
    ref = source.resolve(["orders"])

    schema = source.schema(ref)

    assert conn.statements[1:] == [
        (_DESCRIBE, None),
        (dbx.columns_text("main"), {"schema": "sales", "table": "orders"}),
    ]
    assert schema.names == ["id", "amount", "created", "tags", "address"]
    assert not schema.field("id").nullable
    assert schema.field("amount").nullable
    assert source.descriptor.columns_from == dbx.COLUMNS_FROM_INFORMATION_SCHEMA


@pytest.mark.parametrize(
    "answer",
    [
        "not json",
        "[]",
        json.dumps({"columns": "id"}),
        json.dumps({"columns": ["id"]}),
        json.dumps({"columns": [{"name": "id", "type": {"name": "bigint"}}]}),
        json.dumps({"columns": [{"name": "id", "type": "bigint", "nullable": True}]}),
        json.dumps({"columns": [{"name": 1, "type": {"name": "bigint"}, "nullable": True}]}),
        '{"columns": [{"name": "id", "type": {"name": "double"}, "nullable": NaN}]}',
    ],
)
def test_an_unreadable_describe_answer_falls_back(
    open_source: Callable[..., Opened], answer: str
) -> None:
    source, conn, _ = open_source(_ORDERS, json_metadata=answer)

    schema = source.schema(source.resolve(["orders"]))

    assert _sent(conn)[-1] == dbx.columns_text("main")
    assert len(schema) == 5


def test_a_describe_answer_of_another_shape_falls_back(
    open_source: Callable[..., Opened], monkeypatch: pytest.MonkeyPatch
) -> None:
    from support import live_databricks

    source, conn, _ = open_source(_ORDERS)

    monkeypatch.setattr(
        live_databricks.FakeDatabricksCursor,
        "fetchall",
        lambda self: [("a", "b")] if self.description[0][0] == "json_metadata" else self._rows,
    )

    source.schema(source.resolve(["orders"]))

    assert _sent(conn)[-1] == dbx.columns_text("main")


def test_a_describe_error_after_a_cancel_is_not_retried(
    open_source: Callable[..., Opened], monkeypatch: pytest.MonkeyPatch
) -> None:
    failure = exc.ServerOperationError("[OPERATION_CANCELED] cancelled", {})
    source, conn, _ = open_source(_ORDERS, fail={"dbx.describe_json": failure})
    ref = source.resolve(["orders"])
    adapter = source._adapter
    start = adapter.limit_statements

    def started(seconds: int) -> None:
        # The watchdog cancels just as the column read starts (after its limit is set).
        start(seconds)
        adapter.cancel()

    monkeypatch.setattr(adapter, "limit_statements", started)

    with pytest.raises(SourceError) as raised:
        source.schema(ref)

    assert raised.value.code == "timeout"
    assert _sent(conn)[-1] == _DESCRIBE


def test_a_table_whose_columns_the_principal_cannot_see_is_read_access(
    open_source: Callable[..., Opened],
) -> None:
    empty = FakeTable("main", "sales", "orders", columns=(), rows={})
    source, _, _ = open_source(empty)

    ref = source.resolve(["orders"])
    with pytest.raises(SourceError) as raised:
        source.schema(ref)

    assert raised.value.code == "read-access"
    assert "SELECT" in str(raised.value.hint)


def test_without_a_schema_every_schema_but_the_information_schema_is_listed(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(
        _ORDERS, FakeTable("main", "information_schema", "orders"), url=URL.replace("/sales", "")
    )

    ref = source.resolve(["orders"])

    assert ref.display == "sales.orders"
    assert conn.statements == [(dbx.tables_text("main", False), {"skip": "information_schema"})]


def test_a_schema_in_the_name_is_bound_in_lower_case(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS, url=URL.replace("/sales", ""))

    assert source.resolve(["Sales.Orders"]).display == "sales.orders"
    assert conn.statements == [(_TABLES_IN_SCHEMA, {"schema": "sales"})]


def test_two_spellings_of_one_name_are_ambiguous(open_source: Callable[..., Opened]) -> None:
    source, _, _ = open_source(_ORDERS, FakeTable("main", "sales", "Orders"))

    with pytest.raises(SourceError) as raised:
        source.resolve(["ORDERS"])

    assert raised.value.code == "ambiguous-name"


def test_a_missing_table_names_the_grants(open_source: Callable[..., Opened]) -> None:
    source, _, _ = open_source(_ORDERS)

    with pytest.raises(SourceError) as raised:
        source.resolve(["refunds"])

    assert raised.value.code == "not-found"
    assert "USE CATALOG, USE SCHEMA and SELECT" in str(raised.value.hint)


def test_a_three_part_name_must_name_the_source_catalog(open_source: Callable[..., Opened]) -> None:
    source, _, _ = open_source(_ORDERS)

    assert source.resolve(["main.sales.orders"]).display == "sales.orders"
    with pytest.raises(UsageError, match="another database"):
        source.resolve(["other.sales.orders"])


def test_a_hostile_name_never_reaches_a_statement_text(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS)

    with pytest.raises(SourceError):
        source.resolve(["orders; DROP TABLE y"])

    assert all("DROP" not in text for text in _sent(conn))


def test_a_catalog_table_with_a_hostile_name_is_quoted_as_one_identifier(
    open_source: Callable[..., Opened],
) -> None:
    hostile = FakeTable("main", "sales", "o`rders; DROP")
    source, conn, _ = open_source(hostile)

    ref = source.resolve(["`o``rders; DROP`"])
    source.schema(ref)

    assert _sent(conn)[-1] == "DESCRIBE TABLE EXTENDED `main`.`sales`.`o``rders; DROP` AS JSON"


def test_the_table_list_is_read_once_per_schema(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS)

    source.resolve(["orders"])
    source.resolve(["missing", "orders"])

    assert _sent(conn).count(_TABLES_IN_SCHEMA) == 1


# --- the sample ---------------------------------------------------------------------------------


def test_a_sample_is_one_statement_of_limit_plus_one(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS)
    ref = source.resolve(["orders"])

    result = source.read(ref, ["id", "amount", "created"], SampleLimits(2, 10))

    assert (
        _sent(conn)[-1] == "SELECT `id`, `amount`, `created` FROM `main`.`sales`.`orders` LIMIT 3"
    )
    assert result.rows_read == 2
    assert result.partial
    assert result.stop_reason == "rows"
    assert result.table.column("amount").type == pa.decimal128(12, 2)
    assert result.table.column("created").type == pa.timestamp("us", tz="UTC")


def test_a_small_table_is_read_whole(open_source: Callable[..., Opened]) -> None:
    source, _, _ = open_source(_ORDERS)

    result = source.read(source.resolve(["orders"]), ["id", "tags"], SampleLimits(10, 10))

    assert (result.rows_read, result.partial, result.stop_reason) == (3, False, None)
    assert result.table.column("tags").to_pylist() == [["t0"], ["t1"], ["t2"]]


def test_the_byte_cap_cuts_the_sample(
    open_source: Callable[..., Opened], monkeypatch: pytest.MonkeyPatch
) -> None:
    from contractum.sources.live import sqlbase

    source, _, _ = open_source(_ORDERS, batch=1)
    ref = source.resolve(["orders"])
    real = sqlbase.bounded_read

    def small(*args: Any, **kwargs: Any) -> Any:
        return real(*args, **{**kwargs, "max_bytes": 20})

    monkeypatch.setattr(sqlbase, "bounded_read", small)

    result = source.read(ref, ["id", "amount"], SampleLimits(10, 10))

    assert result.stop_reason == "bytes"
    assert result.partial
    assert 1 <= result.rows_read < 3


def test_a_stuck_sample_is_cancelled_at_the_deadline(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS, stuck=True)
    ref = source.resolve(["orders"])

    with pytest.raises(SourceError) as raised:
        source.read(ref, ["id"], SampleLimits(5, 1))

    assert raised.value.code == "timeout"
    assert conn.cursors[-1].cancelled.is_set()
    assert _sent(conn).count(_sent(conn)[-1]) == 1  # never retried


def test_a_slow_download_keeps_the_rows_read(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS, batch=1, batch_delay=0.7)
    ref = source.resolve(["orders"])

    result = source.read(ref, ["id"], SampleLimits(10, 1))

    assert result.stop_reason == "timeout"
    assert result.partial
    assert 1 <= result.rows_read < 3
    assert conn.cursors[-1].cancelled.is_set()


def test_a_cancel_between_statements_does_nothing(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS)

    source._adapter.cancel()

    assert conn.statements == []


def test_a_new_read_forgets_an_earlier_cancel(open_source: Callable[..., Opened]) -> None:
    source, _, _ = open_source(_ORDERS)
    source._adapter.cancel()

    result = source.read(source.resolve(["orders"]), ["id"], SampleLimits(10, 10))

    assert result.rows_read == 3


def test_a_sample_before_the_connection_opens_is_refused(
    open_source: Callable[..., Opened],
) -> None:
    source, _, _ = open_source(_ORDERS)
    source._adapter.close()

    ref = TableRef(("sales", "orders"), "x")
    rows = source._adapter.sample(ref, [], 1)
    with pytest.raises(UsageError, match="not open"):
        next(rows)


def test_values_that_do_not_fit_the_catalog_type_name_the_column(
    open_source: Callable[..., Opened],
) -> None:
    wide = FakeColumn(
        "amount",
        {"name": "decimal", "precision": 4, "scale": 2},
        "decimal(4,2)",
        "decimal(4,2)",
        pa.decimal128(12, 2),
    )
    from decimal import Decimal

    table = FakeTable(
        "main", "sales", "orders", columns=(wide,), rows={"amount": [Decimal("1234.50")]}
    )
    source, _, _ = open_source(table)

    ref = source.resolve(["orders"])
    limits = SampleLimits(10, 10)
    with pytest.raises(Exception, match="'amount'"):
        source.read(ref, ["amount"], limits)


# --- errors -------------------------------------------------------------------------------------


def _chain_text(error: BaseException) -> str:
    return (
        str(error)
        + repr(error)
        + "".join(traceback.format_exception(error))
        + str(getattr(error, "hint", ""))
    )


def test_a_raw_urllib3_error_holding_the_token_leaks_nothing(
    caplog: pytest.LogCaptureFixture, assert_no_secret: Callable[..., None]
) -> None:
    caplog.set_level(logging.DEBUG)
    failure = max_retry_error(f"connection refused, Authorization: Bearer {PAT_CANARY}")
    fake = FakeWorkspace([_ORDERS], connect_error=failure)

    def connector(**kwargs: Any) -> Any:
        logging.getLogger("urllib3.connectionpool").warning("Retrying after %s", PAT_CANARY)
        logging.getLogger("databricks.sql.backend.thrift_backend").error("HTTPError %s", PAT_CANARY)
        return fake.connect(**kwargs)

    source = dbx.DatabricksSource(parse_source(URL), connect=connector, notice=lambda _: None)
    with pytest.raises(SourceError) as raised:
        source.open()

    assert raised.value.code == "connect"
    assert "MaxRetryError" in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert_no_secret(_chain_text(raised.value), PAT_CANARY)
    assert_no_secret(caplog.text, PAT_CANARY)


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (exc.RequestError("Error during request to server: 403 Forbidden"), "sign-in"),
        (exc.RequestError("HTTP 401 Unauthorized: invalid access token"), "sign-in"),
        (exc.OperationalError("[invalid_client] Client authentication failed"), "sign-in"),
        (max_retry_error("Name or service not known"), "connect"),
        (exc.RequestError("Error during request to server: timed out"), "connect"),
    ],
)
def test_connect_failures_are_told_apart(failure: BaseException, code: str) -> None:
    fake = FakeWorkspace([_ORDERS], connect_error=failure)
    source = dbx.DatabricksSource(parse_source(URL), connect=fake.connect, notice=lambda _: None)

    result = source.probe()

    stage = result.stages[-1]
    assert not stage.ok
    assert stage.name == ("sign-in" if code == "sign-in" else "connect")
    if code == "sign-in":
        assert "CONTRACTUM_SOURCE_TOKEN" in str(stage.hint)


def test_a_service_principal_sign_in_hint_names_the_secret_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_CLIENT_SECRET", M2M_CANARY)
    fake = FakeWorkspace([_ORDERS], connect_error=exc.RequestError("401 Unauthorized"))
    source = dbx.DatabricksSource(
        parse_source(URL + "&client_id=app-1"), connect=fake.connect, notice=lambda _: None
    )

    with pytest.raises(SourceError) as raised:
        source.open()

    assert raised.value.code == "sign-in"
    assert "CONTRACTUM_SOURCE_CLIENT_SECRET" in str(raised.value.hint)
    assert "client_id" in str(raised.value.hint)


def test_a_server_statement_timeout_is_a_timeout(open_source: Callable[..., Opened]) -> None:
    failure = exc.ServerOperationError(
        "[STATEMENT_TIMEOUT] Query has been timed out after 600 seconds.", {}
    )
    source, _, _ = open_source(_ORDERS, fail={"dbx.sample": failure})
    ref = source.resolve(["orders"])

    with pytest.raises(SourceError) as raised:
        source.read(ref, ["id"], SampleLimits(5, 10))

    assert raised.value.code == "timeout"
    assert "600 seconds" in str(raised.value)


def test_another_statement_error_is_a_refused_read(open_source: Callable[..., Opened]) -> None:
    failure = exc.ServerOperationError(f"[INSUFFICIENT_PERMISSIONS] near {PAT_CANARY}", {})
    source, _, _ = open_source(_ORDERS, fail={"dbx.sample": failure})
    ref = source.resolve(["orders"])

    with pytest.raises(SourceError) as raised:
        source.read(ref, ["id"], SampleLimits(5, 10))

    assert raised.value.code == "refused-statement"
    assert PAT_CANARY not in str(raised.value)


def test_a_catalog_answer_without_an_expected_column_is_a_data_load_error(
    open_source: Callable[..., Opened], monkeypatch: pytest.MonkeyPatch
) -> None:
    from support import live_databricks

    from contractum.errors import DataLoadError

    source, _, _ = open_source(_ORDERS)
    real = live_databricks.FakeDatabricksCursor._answer

    def renamed(self: Any, *args: Any) -> Any:
        names, rows = real(self, *args)
        return ["schema_name", *names[1:]], rows

    monkeypatch.setattr(live_databricks.FakeDatabricksCursor, "_answer", renamed)

    with pytest.raises(DataLoadError, match="table_schema"):
        source.resolve(["orders"])


# --- the connection check ----------------------------------------------------------------------


def test_the_connection_check_lists_the_schema(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS, FakeTable("main", "sales", "returns"))

    result = source.probe()

    assert result.ok
    assert [stage.detail for stage in result.stages] == [
        HOST,
        "personal access token",
        "2 tables or views in schema sales",
    ]
    assert result.tables == ("orders", "returns")
    assert _sent(conn) == [_TABLES_IN_SCHEMA]


def test_the_connection_check_of_a_table_reads_its_columns(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS)

    result = source.probe(table="orders")

    assert result.stages[-1].detail == "table sales.orders, 5 columns"
    assert _sent(conn) == [_TABLES_IN_SCHEMA, _DESCRIBE]


def test_the_default_schema_is_default_without_one_in_the_source() -> None:
    source = dbx.DatabricksSource(parse_source(URL.replace("/sales", "")))

    assert source._adapter.default_schema == "default"


def test_close_closes_the_connection(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS)

    source.close()

    assert conn.closed.is_set()


def test_the_service_principal_provider_builds_an_explicit_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from databricks.sdk import config as sdk_config
    from databricks.sdk import oauth
    from databricks.sdk.core import oauth_service_principal

    def no_metadata(host: str, client: Any = None) -> Any:
        raise OSError("no network in unit tests")

    endpoints = oauth.OidcEndpoints(
        authorization_endpoint=f"https://{HOST}/oidc/v1/authorize",
        token_endpoint=f"https://{HOST}/oidc/v1/token",
    )
    monkeypatch.setattr(sdk_config, "get_host_metadata", no_metadata)
    monkeypatch.setattr(sdk_config, "get_endpoints_from_url", lambda url: endpoints)

    provider = dbx.m2m_credentials(HOST, "app-1", M2M_CANARY)
    headers = provider()
    config = headers.__self__  # type: ignore[attr-defined]

    assert isinstance(config, dbx.explicit_config())
    assert config._credentials_strategy is oauth_service_principal
    assert config.config_file == os.devnull
    assert (config.host, config.client_id, config.auth_type) == (
        f"https://{HOST}",
        "app-1",
        "oauth-m2m",
    )
    assert (config.http_timeout_seconds, config.retry_timeout_seconds) == (30, 30)


@pytest.mark.parametrize(
    ("rows", "names"),
    [
        ([], ["json_metadata"]),
        ([("{}",), ("{}",)], ["json_metadata"]),
        ([("{}",)], ["col_name"]),
        ([(b'{"columns": []}',)], ["json_metadata"]),
    ],
)
def test_a_describe_answer_that_is_not_one_json_text_is_unreadable(
    rows: list[tuple[Any, ...]], names: list[str]
) -> None:
    assert dbx._described(rows, names) is None


def test_closing_an_unopened_adapter_does_nothing() -> None:
    adapter = dbx.DatabricksAdapter(parse_source(URL), connect=FakeWorkspace().connect)

    adapter.close()
    adapter._finish(_ClosingCursor())  # a cursor that is not the running one is still closed

    assert _ClosingCursor.closed


class _ClosingCursor:
    closed = False

    def close(self) -> None:
        _ClosingCursor.closed = True


# --- catalog export -----------------------------------------------------------------------------

_COMMENTED = (
    FakeColumn("id", {"name": "bigint"}, "bigint", "long", pa.int64(), False, "Order key"),
    FakeColumn("note", {"name": "string"}, "string", "string", pa.string(), True, ""),
)


def test_the_catalog_export_reads_the_information_schema_with_comments(
    open_source: Callable[..., Opened],
) -> None:
    lines = FakeTable("main", "sales", "lines", _COMMENTED)
    other = FakeTable("main", "staging", "raw", _COMMENTED)
    source, conn, notices = open_source(
        FakeTable("main", "sales", "orders", _COMMENTED), lines, other
    )

    columns = source.catalog("Sales")

    assert conn.statements == [(dbx.catalog_text("main", True), {"schema": "sales"})]
    assert [(c.schema, c.table, c.name, c.type, c.nullable, c.comment) for c in columns] == [
        ("sales", "lines", "id", "bigint", False, "Order key"),
        ("sales", "lines", "note", "string", True, None),
        ("sales", "orders", "id", "bigint", False, "Order key"),
        ("sales", "orders", "note", "string", True, None),
    ]


def test_a_catalog_export_without_a_schema_skips_the_information_schema(
    open_source: Callable[..., Opened],
) -> None:
    other = FakeTable("main", "staging", "raw", _COMMENTED)
    url = f"databricks://{HOST}/main?http_path={HTTP_PATH}"
    source, conn, _ = open_source(_ORDERS, other, url=url)

    columns = source.catalog(None)

    assert conn.statements == [(dbx.catalog_text("main", False), {"skip": "information_schema"})]
    assert {c.schema for c in columns} == {"sales", "staging"}


def test_a_hostile_schema_is_a_bound_parameter_and_a_hostile_name_plain_text(
    open_source: Callable[..., Opened],
) -> None:
    hostile = "x`; drop table t; --"
    source, conn, _ = open_source(FakeTable("main", hostile, "=cmd|'/c calc'!A1", _COMMENTED))

    columns = source.catalog(hostile)

    assert _sent(conn) == [dbx.catalog_text("main", True)]
    assert hostile not in _sent(conn)[0]
    assert {c.table for c in columns} == {"=cmd|'/c calc'!A1"}
