"""The Snowflake adapter without an account: sign-in keywords, catalog reads, the sample, errors.

``SnowflakeSource`` gets the driver-faithful fake of ``support.live_snowflake`` through its
``connect`` factory. The fake records every statement, answers only statements the gate's
Snowflake templates accept, raises the connector's real exception classes and hands rows over as
Arrow tables, so the recorded statements are the full list of what the adapter would send.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from support.drivers import require_driver

from contractum.errors import DataLoadError, ExtraNotInstalledError, SourceError, UsageError
from contractum.sources import load_dataset
from contractum.sources.live import CONNECTORS, SampleLimits, TableRef, connect, typemap
from contractum.sources.live.credentials import SecretValues
from contractum.sources.live.spec import SourceSpec, parse_source
from contractum.sources.live.sqlbase import bounded_read

require_driver("snowflake.connector")
require_driver("sqlglot")

from snowflake.connector import errors  # noqa: E402  (needs the snowflake extra)
from support.live_snowflake import (  # noqa: E402
    FakeAccount,
    FakeColumn,
    FakeSnowflakeConnection,
    FakeTable,
)

from contractum.sources.live import snowflake as sf  # noqa: E402

PASSPHRASE = "sf-passphrase-canary-Qw8Zr3"
PAT_CANARY = "sf-pat-canary-Lm4Tx9Vb"
_ORDERS = FakeTable("SHOP", "PUBLIC", "ORDERS")
_SHOW_TABLES_IN_SCHEMA = "SHOW TABLES IN SCHEMA"
_SHOW_COLUMNS = 'SHOW COLUMNS IN TABLE "SHOP"."PUBLIC"."ORDERS"'


@pytest.fixture(autouse=True)
def _no_ambient_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTRACTUM_KEYRING", "0")
    for name in ("CONTRACTUM_SOURCE_KEY_PASSPHRASE", "CONTRACTUM_SOURCE_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    """A key file path that exists (the fake never reads it)."""
    path = tmp_path / "rsa_key.p8"
    path.write_text("not a real key\n", encoding="utf-8")
    return path


def _url(key_file: Path, *, schema: str = "/PUBLIC", query: str = "&warehouse=REPORTING") -> str:
    return (
        f"snowflake://reader@acme-prod/SHOP{schema}?auth=keypair&private_key_file={key_file}{query}"
    )


Opened = tuple[Any, FakeSnowflakeConnection, list[str]]


@pytest.fixture
def open_source(key_file: Path) -> Callable[..., Opened]:
    """Open a SnowflakeSource on a fake account; return it, its connection and its notices."""

    def open_(
        *tables: FakeTable, url: str | None = None, **account: Any
    ) -> tuple[Any, FakeSnowflakeConnection, list[str]]:
        fake = FakeAccount(list(tables), **account)
        notices: list[str] = []

        def connector(**kwargs: Any) -> FakeSnowflakeConnection:
            fake.connections.append(FakeSnowflakeConnection(fake, kwargs))
            return fake.connections[-1]

        source = sf.SnowflakeSource(
            parse_source(url or _url(key_file)), connect=connector, notice=notices.append
        )
        assert fake.connections == []  # the connection opens on first use
        source.open()
        return source, fake.connections[0], notices

    return open_


# --- sign-in keywords ---------------------------------------------------------------------------


def test_key_pair_sign_in_passes_explicit_keywords_only(key_file: Path) -> None:
    spec = parse_source(_url(key_file) + "&role=ANALYST")

    kwargs = sf.connect_kwargs(
        SourceSpec(**{**spec.__dict__, "auth": "keypair"}),
        SecretValues(key_passphrase=PASSPHRASE),
    )

    assert kwargs == {
        "account": "acme-prod",
        "user": "reader",
        "database": "SHOP",
        "schema": "PUBLIC",
        "warehouse": "REPORTING",
        "role": "ANALYST",
        "authenticator": "SNOWFLAKE_JWT",
        "private_key_file": str(key_file),
        "private_key_password": PASSPHRASE,
        "login_timeout": 30,
        "connect_timeout": 30,
        "query_timeout": 600,
        "session_parameters": {"STATEMENT_TIMEOUT_IN_SECONDS": 600},
        "timezone": "UTC",
        "client_store_temporary_credential": False,
        "arrow_number_to_decimal": True,
        "force_microsecond_precision": True,
    }


def test_a_key_without_a_passphrase_sends_no_passphrase_keyword(key_file: Path) -> None:
    spec = parse_source(_url(key_file, schema="", query=""))

    kwargs = sf.connect_kwargs(spec, SecretValues())

    assert "private_key_password" not in kwargs
    assert {"schema", "warehouse", "role"}.isdisjoint(kwargs)


def test_a_token_sign_in_passes_the_token_and_no_key() -> None:
    spec = parse_source("snowflake://reader@acme-prod/SHOP?auth=pat")

    kwargs = sf.connect_kwargs(spec, SecretValues(token=PAT_CANARY), timeout=60)

    assert kwargs["authenticator"] == "PROGRAMMATIC_ACCESS_TOKEN"
    assert kwargs["token"] == PAT_CANARY
    assert kwargs["query_timeout"] == 60
    assert kwargs["session_parameters"] == {"STATEMENT_TIMEOUT_IN_SECONDS": 60}
    assert not {"private_key_file", "private_key_password", "password"} & set(kwargs)


def test_no_keyword_names_a_saved_connection(key_file: Path) -> None:
    for spec, secrets in (
        (parse_source(_url(key_file)), SecretValues(key_passphrase=PASSPHRASE)),
        (
            parse_source("snowflake://reader@acme-prod/SHOP?auth=pat"),
            SecretValues(token=PAT_CANARY),
        ),
    ):
        kwargs = sf.connect_kwargs(spec, secrets)
        assert not {"connection_name", "connections_file_path", "config"} & set(kwargs)
        assert kwargs["client_store_temporary_credential"] is False


def test_the_secrets_come_from_the_environment(
    open_source: Callable[..., Opened], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_KEY_PASSPHRASE", PASSPHRASE)

    _, conn, _ = open_source(_ORDERS)

    assert conn.kwargs["private_key_password"] == PASSPHRASE
    assert conn.kwargs["authenticator"] == "SNOWFLAKE_JWT"


def test_a_key_file_alone_means_key_pair(key_file: Path) -> None:
    spec = parse_source(f"snowflake://reader@acme-prod/SHOP?private_key_file={key_file}")

    adapter = sf.SnowflakeAdapter(spec, connect=lambda **kwargs: None)

    assert adapter.descriptor.auth == "keypair"


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("snowflake://acme-prod/SHOP?auth=pat", "needs a user name"),
        ("snowflake://reader@acme-prod/SHOP", "needs a sign-in method"),
        ("snowflake://reader@acme-prod/SHOP?auth=keypair", "needs private_key_file"),
        ("snowflake://reader@acme-prod/SHOP?auth=pat", "needs a programmatic access token"),
        (
            "snowflake://reader@acme-prod/SHOP?auth=keypair&private_key_file=/nope/rsa_key.p8",
            "does not exist",
        ),
    ],
)
def test_an_incomplete_sign_in_is_refused_before_connecting(url: str, message: str) -> None:
    opened: list[Any] = []

    with pytest.raises(UsageError, match=message):
        sf.SnowflakeAdapter(parse_source(url), connect=opened.append)

    assert opened == []


def test_a_token_source_takes_no_key_file(key_file: Path) -> None:
    url = f"snowflake://reader@acme-prod/SHOP?auth=pat&private_key_file={key_file}"

    with pytest.raises(UsageError, match="takes no private_key_file"):
        sf.SnowflakeAdapter(parse_source(url))


def test_a_spec_without_an_account_is_refused() -> None:
    with pytest.raises(UsageError, match="account and a database"):
        sf.SnowflakeAdapter(SourceSpec(kind="snowflake", database="SHOP", username="r"))


def test_the_descriptor_holds_no_secret(
    open_source: Callable[..., Opened], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_KEY_PASSPHRASE", PASSPHRASE)

    source, _, _ = open_source(_ORDERS)

    assert source.descriptor.kind == "snowflake"
    assert (source.descriptor.host, source.descriptor.port) == ("acme-prod", None)
    assert (source.descriptor.database, source.descriptor.schema) == ("SHOP", "PUBLIC")
    assert source.descriptor.auth == "keypair"
    assert source.descriptor.tls == sf.TLS_DEFAULT
    assert PASSPHRASE not in repr(source.descriptor)
    assert PASSPHRASE not in repr(source._adapter)


def test_the_registry_opens_a_snowflake_url(
    key_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import snowflake.connector

    seen: list[dict[str, Any]] = []

    def fake_connect(**kwargs: Any) -> FakeSnowflakeConnection:
        seen.append(kwargs)
        return FakeSnowflakeConnection(FakeAccount([_ORDERS]), kwargs)

    monkeypatch.setattr(snowflake.connector, "connect", fake_connect)
    assert CONNECTORS["snowflake"] == "contractum.sources.live.snowflake:SnowflakeSource"

    with connect(_url(key_file)) as live:
        assert live.resolve(["orders"]).display == "PUBLIC.ORDERS"

    assert seen[0]["account"] == "acme-prod"


def test_without_the_extra_the_message_names_it(
    key_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import builtins

    real_import = builtins.__import__

    def no_snowflake(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("snowflake"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_snowflake)

    spec = parse_source(_url(key_file))
    with pytest.raises(ExtraNotInstalledError, match=r"contractum\[snowflake\]"):
        sf.SnowflakeAdapter(spec)


# --- catalog reads ------------------------------------------------------------------------------


def test_a_lower_case_contract_name_finds_the_upper_case_table_in_one_show(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS, FakeTable("SHOP", "PUBLIC", "CUSTOMERS"))

    ref = source.resolve(["orders"])

    assert ref == TableRef(("PUBLIC", "ORDERS"), "PUBLIC.ORDERS")
    assert conn.statements == [_SHOW_TABLES_IN_SCHEMA]


def test_schema_only_sends_only_the_warehouse_free_catalog_commands(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, notices = open_source(_ORDERS)

    loaded = load_dataset(source, object_name="orders", schema_only=True)

    assert conn.statements == [_SHOW_TABLES_IN_SCHEMA, _SHOW_COLUMNS]
    assert notices == []
    schema = loaded.schema
    assert schema.names == ["ID", "AMOUNT", "CREATED", "NOTE"]
    assert schema.field("ID").type == pa.decimal128(38, 0)
    assert typemap.INTEGER_COMPATIBLE_KEY in (schema.field("ID").metadata or {})
    assert not schema.field("ID").nullable
    assert schema.field("AMOUNT").type == pa.decimal128(12, 2)
    assert schema.field("CREATED").type == pa.timestamp("us")
    assert schema.field("NOTE").type == pa.string()


def test_without_a_schema_in_the_source_the_whole_database_is_listed(
    open_source: Callable[..., Opened], key_file: Path
) -> None:
    sales = FakeTable("SHOP", "SALES", "ORDERS")
    source, conn, _ = open_source(_ORDERS, sales, url=_url(key_file, schema=""))

    ref = source.resolve(["sales.orders"])

    assert ref.display == "SALES.ORDERS"
    assert conn.statements == ["SHOW TABLES IN DATABASE"]
    with pytest.raises(SourceError) as caught:
        source.resolve(["orders"])
    assert caught.value.code == "ambiguous-name"


def test_a_schema_of_another_spelling_is_matched_by_the_client(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS, FakeTable("SHOP", "SALES", "ORDERS"))

    assert source.resolve(["public.orders"]).display == "PUBLIC.ORDERS"
    assert source.resolve(["sales.orders"]).display == "SALES.ORDERS"
    assert conn.statements == [_SHOW_TABLES_IN_SCHEMA, "SHOW TABLES IN DATABASE"]


def test_an_exact_schema_spelling_wins_over_a_folded_one(
    open_source: Callable[..., Opened], key_file: Path
) -> None:
    source, _, _ = open_source(
        FakeTable("SHOP", "Sales", "ORDERS"),
        FakeTable("SHOP", "SALES", "ORDERS"),
        url=_url(key_file, schema=""),
    )

    assert source.resolve(["Sales.ORDERS"]).display == "Sales.ORDERS"
    assert source.resolve(["SALES.orders"]).display == "SALES.ORDERS"
    with pytest.raises(SourceError) as caught:
        source.resolve(["sales.orders"])
    assert caught.value.code == "ambiguous-name"


def test_two_spellings_of_one_name_are_ambiguous(open_source: Callable[..., Opened]) -> None:
    source, _, _ = open_source(_ORDERS, FakeTable("SHOP", "PUBLIC", "Orders"))

    with pytest.raises(SourceError) as caught:
        source.resolve(["orders"])

    assert caught.value.code == "ambiguous-name"
    assert "PUBLIC.ORDERS, PUBLIC.Orders" in str(caught.value)
    assert source.resolve(["Orders"]).display == "PUBLIC.Orders"


def test_a_missing_table_names_the_grants(open_source: Callable[..., Opened]) -> None:
    source, _, _ = open_source(_ORDERS)

    with pytest.raises(SourceError) as caught:
        source.resolve(["invoices"])

    assert caught.value.code == "not-found"
    assert "USAGE" in (caught.value.hint or "")
    assert "SELECT" in (caught.value.hint or "")


_HOSTILE = [
    pytest.param("orders; DROP TABLE x", id="stacked-drop"),
    pytest.param('orders"; DROP TABLE x; --', id="quote-escape"),
    pytest.param('x" IN ACCOUNT; SHOW USERS; --', id="show-escape"),
    pytest.param("a.b.c.d", id="four-parts"),
    pytest.param("x" * 200, id="over-long"),
    pytest.param("x\x00y", id="nul"),
    pytest.param("orders\u202e", id="bidi-override"),
    pytest.param("IDENTIFIER('x')", id="dynamic-identifier"),
]


@pytest.mark.parametrize("candidate", _HOSTILE)
def test_a_hostile_name_never_reaches_a_statement(
    open_source: Callable[..., Opened], candidate: str
) -> None:
    source, conn, _ = open_source(_ORDERS)

    with pytest.raises((UsageError, SourceError)) as caught:
        source.resolve([candidate])

    if isinstance(caught.value, SourceError):
        assert caught.value.code == "not-found"
    assert set(conn.statements) <= {_SHOW_TABLES_IN_SCHEMA, "SHOW TABLES IN DATABASE"}
    assert all(candidate not in text for text in conn.statements)


def test_a_catalog_table_with_a_hostile_name_is_quoted_as_one_identifier(
    open_source: Callable[..., Opened],
) -> None:
    import sqlglot

    hostile = 'x"; DROP TABLE ORDERS; --'
    source, conn, notices = open_source(FakeTable("SHOP", "PUBLIC", hostile))

    ref = source.resolve([f'"{hostile.replace(chr(34), chr(34) * 2)}"'])
    result = source.read(ref, ["ID"], SampleLimits(5, 60))

    columns, sample = conn.statements[-2:]
    assert columns == 'SHOW COLUMNS IN TABLE "SHOP"."PUBLIC"."x""; DROP TABLE ORDERS; --"'
    assert sample == 'SELECT "ID" FROM "SHOP"."PUBLIC"."x""; DROP TABLE ORDERS; --" LIMIT 6'
    tree = sqlglot.parse_one(sample, read="snowflake")
    assert [table.name for table in tree.find_all(sqlglot.exp.Table)] == [hostile]
    assert result.table.column("ID").to_pylist() == [Decimal(1), Decimal(2), Decimal(3)]
    assert len(notices) == 1


def test_a_failing_show_columns_falls_back_to_describe(
    open_source: Callable[..., Opened],
) -> None:
    failure = errors.ProgrammingError(
        "SQL compilation error: unsupported feature", errno=2003, sqlstate="0A000"
    )
    source, conn, _ = open_source(_ORDERS, fail={"sf.columns": failure})

    schema = source.schema(source.resolve(["ORDERS"]))

    assert conn.statements[1:] == [_SHOW_COLUMNS, 'DESCRIBE TABLE "SHOP"."PUBLIC"."ORDERS"']
    assert schema.names == ["ID", "AMOUNT", "CREATED", "NOTE"]
    assert schema.field("ID").type == pa.decimal128(38, 0)
    assert not schema.field("ID").nullable
    assert schema.field("AMOUNT").type == pa.decimal128(12, 2)
    assert schema.field("CREATED").type == pa.timestamp("us")
    assert schema.field("NOTE").type == pa.string()


def test_a_failing_describe_after_show_columns_is_a_source_error(
    open_source: Callable[..., Opened],
) -> None:
    show = errors.ProgrammingError("SHOW refused", errno=3001, sqlstate="42501")
    describe = errors.ProgrammingError("DESCRIBE refused", errno=3001, sqlstate="42501")
    source, _, _ = open_source(_ORDERS, fail={"sf.columns": show, "sf.describe": describe})
    ref = source.resolve(["ORDERS"])

    with pytest.raises(SourceError) as caught:
        source.schema(ref)

    assert caught.value.code == "refused-statement"
    assert "DESCRIBE refused" in str(caught.value)


def test_another_show_columns_error_does_not_fall_back(
    open_source: Callable[..., Opened],
) -> None:
    failure = errors.DatabaseError("Connection reset", errno=250003)
    source, conn, _ = open_source(_ORDERS, fail={"sf.columns": failure})

    ref = source.resolve(["ORDERS"])
    with pytest.raises(SourceError, match="Connection reset"):
        source.schema(ref)

    assert not any(text.startswith("DESCRIBE") for text in conn.statements)


def test_ten_thousand_show_columns_rows_are_a_truncated_column_list(
    open_source: Callable[..., Opened],
) -> None:
    source, _, _ = open_source(_ORDERS)
    ref = source.resolve(["ORDERS"])
    source._adapter._listings.clear()
    conn = source._adapter._conn
    conn.account.show_rows = sf.SHOW_LIMIT

    with pytest.raises(SourceError) as caught:
        source.schema(ref)

    assert caught.value.code == "truncated-catalog"
    assert "column list of PUBLIC.ORDERS" in str(caught.value)
    assert "10,000" in str(caught.value)


def test_ten_thousand_show_tables_rows_are_a_truncated_table_list(
    open_source: Callable[..., Opened],
) -> None:
    source, _, _ = open_source(_ORDERS, show_rows=sf.SHOW_LIMIT)

    with pytest.raises(SourceError) as caught:
        source.resolve(["ORDERS"])

    assert caught.value.code == "truncated-catalog"
    assert "table list" in str(caught.value)


def test_one_row_fewer_than_the_limit_is_a_full_answer(
    open_source: Callable[..., Opened],
) -> None:
    source, _, _ = open_source(_ORDERS, show_rows=sf.SHOW_LIMIT - 1)

    assert source.resolve(["ORDERS"]).display == "PUBLIC.ORDERS"


def test_a_table_whose_columns_the_role_cannot_see_is_read_access(
    open_source: Callable[..., Opened],
) -> None:
    source, _, _ = open_source(FakeTable("SHOP", "PUBLIC", "HIDDEN", columns=(), rows={}))

    ref = source.resolve(["HIDDEN"])
    with pytest.raises(SourceError) as caught:
        source.schema(ref)

    assert caught.value.code == "read-access"


def test_an_answer_without_an_expected_column_is_a_data_load_error(
    open_source: Callable[..., Opened], monkeypatch: pytest.MonkeyPatch
) -> None:
    from support import live_snowflake

    monkeypatch.setattr(
        live_snowflake, "SHOW_TABLES_FIELDS", ("created_on", "table", "database_name", "x")
    )
    source, _, _ = open_source(_ORDERS)

    with pytest.raises(DataLoadError, match="no 'name' column"):
        source.resolve(["ORDERS"])


def test_a_parsed_data_type_object_is_read_like_its_json_text() -> None:
    assert sf._type_json({"type": "REAL"}) == '{"type": "REAL"}'
    assert sf._type_json('{"type":"REAL"}') == '{"type":"REAL"}'


# --- the sample ---------------------------------------------------------------------------------


def test_a_sample_reads_the_resolved_columns_after_one_warehouse_notice(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, notices = open_source(_ORDERS)

    loaded = load_dataset(
        source, object_name="orders", columns=["amount", "id", "created"], ignore_case=True
    )

    sample = conn.statements[-1]
    assert sample == 'SELECT "AMOUNT", "ID", "CREATED" FROM "SHOP"."PUBLIC"."ORDERS" LIMIT 10001'
    assert [text for text in conn.statements if text.startswith("SELECT")] == [sample]
    assert notices == [
        "Snowflake: the sample runs on warehouse REPORTING; if it is suspended, it starts, "
        "and Snowflake may bill for it"
    ]
    table = loaded.table
    assert table.column("ID").to_pylist() == [Decimal(1), Decimal(2), Decimal(3)]
    assert table.column("AMOUNT").to_pylist() == [Decimal("1.50"), Decimal("2.50"), Decimal("3.50")]
    assert table.column("CREATED").type == pa.timestamp("us")
    assert table.column("CREATED").to_pylist()[0] == dt.datetime(2026, 1, 1, 12, 0, 0, 123456)
    assert (loaded.rows_total, loaded.partial) == (3, False)


def test_the_notice_comes_before_the_sample_statement(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS)
    ref = source.resolve(["ORDERS"])
    source.schema(ref)
    seen_at: list[int] = []
    source._notice = lambda text: seen_at.append(len(conn.statements))

    source.read(ref, ["ID"], SampleLimits(5, 60))

    assert seen_at == [2]
    assert conn.statements[2].startswith("SELECT")


def test_a_sample_without_a_warehouse_is_refused_before_any_row_statement(
    open_source: Callable[..., Opened], key_file: Path
) -> None:
    source, conn, notices = open_source(_ORDERS, url=_url(key_file, query=""))

    with pytest.raises(UsageError, match="needs a warehouse") as caught:
        load_dataset(source, object_name="orders", columns=["ID"])

    assert "--schema-only" in (caught.value.hint or "")
    assert notices == []
    assert not any(text.startswith("SELECT") for text in conn.statements)
    assert load_dataset(source, object_name="orders", schema_only=True).schema_only


def test_the_row_limit_reads_one_extra_row(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS)
    ref = source.resolve(["ORDERS"])

    result = source.read(ref, ["ID", "NOTE"], SampleLimits(2, 60))

    assert conn.statements[-1].endswith("LIMIT 3")
    assert (result.rows_read, result.partial, result.stop_reason) == (2, True, "rows")


def test_the_byte_cap_cuts_the_sample(open_source: Callable[..., Opened]) -> None:
    rows = {key: values * 20 for key, values in FakeTable("S", "P", "T").rows.items()}
    source, _, _ = open_source(FakeTable("SHOP", "PUBLIC", "ORDERS", rows=rows))
    ref = source.resolve(["ORDERS"])
    schema = source.schema(ref)
    adapter = source._adapter
    fields = [schema.field("NOTE")]

    result = bounded_read(
        lambda: adapter.sample(ref, fields, 61),
        pa.schema(fields),
        SampleLimits(60, 60),
        adapter.cancel,
        max_bytes=100,
    )

    assert result.stop_reason == "bytes"
    assert 0 < result.rows_read < 60


def test_a_stuck_sample_is_stopped_at_the_deadline_by_closing_the_session(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS, stuck=True)
    ref = source.resolve(["ORDERS"])
    source.schema(ref)

    with pytest.raises(SourceError) as caught:
        source.read(ref, ["ID"], SampleLimits(5, 1))

    assert caught.value.code == "timeout"
    assert conn.close_calls == [False]
    assert len([text for text in conn.statements if text.startswith("SELECT")]) == 1


def test_a_slow_download_keeps_the_rows_read_and_is_not_retried(
    open_source: Callable[..., Opened],
) -> None:
    rows = {key: values * 50 for key, values in FakeTable("S", "P", "T").rows.items()}
    source, conn, _ = open_source(
        FakeTable("SHOP", "PUBLIC", "ORDERS", rows=rows), batch=10, batch_delay=0.4
    )
    ref = source.resolve(["ORDERS"])
    source.schema(ref)

    result = source.read(ref, ["ID"], SampleLimits(150, 1))

    assert result.stop_reason == "timeout"
    assert result.partial
    assert 0 < result.rows_read < 150
    sample_ids = [cursor.sfqid for cursor in conn.cursors if cursor._table is not None]
    assert conn.aborted == sample_ids
    assert conn.close_calls == [False]
    assert len([text for text in conn.statements if text.startswith("SELECT")]) == 1


def test_a_running_query_with_a_known_id_is_aborted_not_closed(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS)
    adapter = source._adapter
    cursor = adapter._start(conn)
    cursor.sfqid = "01b2c3d4-running"

    adapter.cancel()

    assert conn.aborted == ["01b2c3d4-running"]
    assert conn.close_calls == []
    assert adapter.is_cancelled(RuntimeError("anything after a cancel"))
    adapter.limit_statements(60)
    assert not adapter.is_cancelled(RuntimeError("a later failure"))


def test_finishing_another_cursor_keeps_the_running_one_cancellable(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS)
    adapter = source._adapter
    older = adapter._start(conn)
    running = adapter._start(conn)
    running.sfqid = "01b2c3d4-still-running"

    adapter._finish(older)
    adapter.cancel()

    assert older.closed
    assert conn.aborted == ["01b2c3d4-still-running"]


def test_an_abort_that_fails_closes_the_session(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS)
    adapter = source._adapter
    cursor = adapter._start(conn)
    cursor.sfqid = "01b2c3d4-gone"

    def broken(qid: str) -> bool:
        raise errors.OperationalError("abort failed")

    cursor.abort_query = broken
    adapter.cancel()

    assert conn.close_calls == [False]


def test_a_cancel_between_statements_does_nothing(open_source: Callable[..., Opened]) -> None:
    source, conn, _ = open_source(_ORDERS)

    source._adapter.cancel()

    assert (conn.aborted, conn.close_calls) == ([], [])


def test_a_sample_of_a_table_whose_columns_were_not_read_is_refused(
    open_source: Callable[..., Opened],
) -> None:
    source, _, _ = open_source(_ORDERS)
    ref = TableRef(("PUBLIC", "ORDERS"), "PUBLIC.ORDERS")

    fields = [pa.field("ID", pa.int64())]
    rows = source._adapter.sample(ref, fields, 3)
    with pytest.raises(UsageError, match="were not read"):
        next(rows)


def test_a_closed_connection_is_reported_not_crashed(open_source: Callable[..., Opened]) -> None:
    source, _, _ = open_source(_ORDERS)
    adapter = source._adapter
    adapter.close()
    adapter.close()

    with pytest.raises(UsageError, match="not open"):
        adapter.table_rows("PUBLIC")


def test_values_that_do_not_fit_the_catalog_type_name_the_column(
    open_source: Callable[..., Opened],
) -> None:
    wrong = FakeColumn("ID", {"type": "FIXED", "precision": 3, "scale": 0}, "NUMBER(3,0)")
    table = FakeTable("SHOP", "PUBLIC", "ORDERS", columns=(wrong,), rows={"ID": [1, 2, 300]})
    source, _, _ = open_source(table)
    ref = source.resolve(["ORDERS"])
    source.schema(ref)
    source._adapter._databases[ref.parts] = "SHOP"
    source._schemas[ref.parts] = pa.schema([pa.field("ID", pa.int8())])

    with pytest.raises(DataLoadError, match="column 'ID'"):
        source.read(ref, ["ID"], SampleLimits(5, 60))


# --- errors and the connection check ------------------------------------------------------------


def _failing_connect(error: Exception) -> Callable[..., Any]:
    def connector(**kwargs: Any) -> Any:
        raise error

    return connector


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (
            errors.DatabaseError("Incorrect username or password was specified.", errno=390100),
            "sign-in",
        ),
        (errors.DatabaseError("JWT token is invalid.", errno=390144), "sign-in"),
        (errors.ProgrammingError("Invalid private key: could not decrypt", errno=-1), "sign-in"),
        (errors.DatabaseError("Programmatic access token is invalid", errno=-1), "sign-in"),
        (
            errors.OperationalError("Could not connect to Snowflake backend", errno=250001),
            "connect",
        ),
    ],
)
def test_connect_failures_are_told_apart(
    key_file: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, code: str
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_KEY_PASSPHRASE", PASSPHRASE)
    source = sf.SnowflakeSource(parse_source(_url(key_file)), connect=_failing_connect(error))

    with pytest.raises(SourceError) as caught:
        source.open()

    assert caught.value.code == code
    if code == "sign-in":
        assert "CONTRACTUM_SOURCE_KEY_PASSPHRASE" in (caught.value.hint or "")
        assert "public key" in (caught.value.hint or "")


def test_a_token_sign_in_hint_names_the_token_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_TOKEN", PAT_CANARY)
    failure = errors.DatabaseError("Programmatic access token is invalid", errno=394400)
    source = sf.SnowflakeSource(
        parse_source("snowflake://reader@acme-prod/SHOP?auth=pat"),
        connect=_failing_connect(failure),
    )

    with pytest.raises(SourceError) as caught:
        source.open()

    assert caught.value.code == "sign-in"
    assert "CONTRACTUM_SOURCE_TOKEN" in (caught.value.hint or "")


def test_a_server_statement_timeout_is_a_timeout(open_source: Callable[..., Opened]) -> None:
    failure = errors.ProgrammingError(
        "Statement reached its statement or warehouse timeout of 600 second(s) and was canceled.",
        errno=630,
        sqlstate="57014",
    )
    source, _, _ = open_source(_ORDERS, fail={"sf.tables": failure})

    with pytest.raises(SourceError) as caught:
        source.resolve(["ORDERS"])

    assert caught.value.code == "timeout"
    assert "600 seconds" in str(caught.value)


def test_the_connection_check_lists_the_schema_without_a_warehouse(
    open_source: Callable[..., Opened], key_file: Path
) -> None:
    source, conn, notices = open_source(
        _ORDERS, FakeTable("SHOP", "PUBLIC", "CUSTOMERS"), url=_url(key_file, query="")
    )

    result = source.probe()

    assert result.ok
    assert [stage.name for stage in result.stages] == ["connect", "sign-in", "structure"]
    assert result.stages[0].detail == "acme-prod"
    assert result.stages[1].detail == "reader"
    assert result.stages[2].detail == "2 tables or views in schema PUBLIC"
    assert result.tables == ("CUSTOMERS", "ORDERS")
    assert conn.statements == [_SHOW_TABLES_IN_SCHEMA]
    assert notices == []


def test_the_connection_check_of_a_table_reads_its_columns(
    open_source: Callable[..., Opened],
) -> None:
    source, conn, _ = open_source(_ORDERS)

    result = source.probe("orders")

    assert result.stages[-1].detail == "table PUBLIC.ORDERS, 4 columns"
    assert conn.statements == [_SHOW_TABLES_IN_SCHEMA, _SHOW_COLUMNS]


def test_the_default_schema_is_public_without_one_in_the_source(key_file: Path) -> None:
    adapter = sf.SnowflakeAdapter(parse_source(_url(key_file, schema="")))

    assert adapter.default_schema == "PUBLIC"
    assert repr(adapter) == "SnowflakeAdapter('acme-prod', 'SHOP')"


def test_a_show_columns_error_after_a_cancel_is_not_retried_as_describe(
    open_source: Callable[..., Opened], monkeypatch: pytest.MonkeyPatch
) -> None:
    failure = errors.ProgrammingError("SQL execution canceled", errno=-1)
    source, conn, _ = open_source(_ORDERS, fail={"sf.columns": failure})
    ref = source.resolve(["ORDERS"])
    _cancel_when_the_column_read_starts(source._adapter, monkeypatch)

    with pytest.raises(SourceError) as caught:
        source.schema(ref)

    assert caught.value.code == "timeout"
    assert not any(text.startswith("DESCRIBE") for text in conn.statements)


def test_an_aborted_download_that_ends_normally_is_still_a_cancel(
    open_source: Callable[..., Opened], monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.live_snowflake import FakeSnowflakeCursor

    monkeypatch.setattr(FakeSnowflakeCursor, "abort_query", lambda self, qid: True)
    source, conn, _ = open_source(_ORDERS)
    ref = source.resolve(["ORDERS"])
    schema = source.schema(ref)
    adapter = source._adapter
    batches = adapter.sample(ref, [schema.field("ID")], 4)

    next(batches)
    adapter.cancel()
    with pytest.raises(sf._Cancelled):
        list(batches)

    assert conn.close_calls == []
    assert adapter.is_cancelled(sf._Cancelled("x"))


def _cancel_when_the_column_read_starts(adapter: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The watchdog cancels just as the next catalog read starts (after its limit is set)."""
    start = adapter.limit_statements

    def started(seconds: int) -> None:
        start(seconds)
        adapter.cancel()

    monkeypatch.setattr(adapter, "limit_statements", started)


# --- catalog export -----------------------------------------------------------------------------

_COMMENTED = (
    FakeColumn(
        "ID",
        {"type": "FIXED", "precision": 38, "scale": 0, "nullable": False},
        "NUMBER(38,0)",
        False,
        "Order key",
    ),
    FakeColumn(
        "AMOUNT", {"type": "FIXED", "precision": 12, "scale": 2, "nullable": True}, "NUMBER(12,2)"
    ),
)


def test_the_catalog_export_is_one_show_columns_in_the_schema_with_comments(
    open_source: Callable[..., Opened],
) -> None:
    lines = FakeTable("SHOP", "PUBLIC", "LINES", _COMMENTED)
    other = FakeTable("SHOP", "STAGING", "RAW", _COMMENTED)
    source, conn, notices = open_source(
        FakeTable("SHOP", "PUBLIC", "ORDERS", _COMMENTED), lines, other
    )

    columns = source.catalog(None)

    assert conn.statements == ['SHOW COLUMNS IN SCHEMA "SHOP"."PUBLIC"']
    assert [(c.schema, c.table, c.name, c.type, c.nullable, c.comment) for c in columns] == [
        ("PUBLIC", "LINES", "ID", "NUMBER(38,0)", False, "Order key"),
        ("PUBLIC", "LINES", "AMOUNT", "NUMBER(12,2)", True, None),
        ("PUBLIC", "ORDERS", "ID", "NUMBER(38,0)", False, "Order key"),
        ("PUBLIC", "ORDERS", "AMOUNT", "NUMBER(12,2)", True, None),
    ]
    assert notices == []  # no warehouse starts for a catalog read


def test_a_catalog_export_without_a_schema_reads_the_whole_database(
    open_source: Callable[..., Opened], key_file: Path
) -> None:
    other = FakeTable("SHOP", "STAGING", "RAW", _COMMENTED)
    source, conn, _ = open_source(_ORDERS, other, url=_url(key_file, schema=""))

    columns = source.catalog(None)

    assert conn.statements == ['SHOW COLUMNS IN DATABASE "SHOP"']
    assert {c.schema for c in columns} == {"PUBLIC", "STAGING"}


def test_a_hostile_schema_is_quoted_and_never_alters_the_statement(
    open_source: Callable[..., Opened],
) -> None:
    hostile = 'X"; DROP TABLE T; --'
    source, conn, _ = open_source(FakeTable("SHOP", hostile, "=cmd|'/c calc'!A1", _COMMENTED))

    columns = source.catalog(hostile)

    assert conn.statements == ['SHOW COLUMNS IN SCHEMA "SHOP"."X""; DROP TABLE T; --"']
    assert {c.table for c in columns} == {"=cmd|'/c calc'!A1"}


def test_a_catalog_at_the_show_limit_is_refused_as_truncated(
    open_source: Callable[..., Opened],
) -> None:
    source, _, _ = open_source(_ORDERS, show_rows=sf.SHOW_LIMIT)

    with pytest.raises(SourceError) as caught:
        source.catalog(None)
    assert caught.value.code == "truncated-catalog"
