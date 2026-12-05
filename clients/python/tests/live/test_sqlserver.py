"""A real SQL Server 2022 (the ``sqlserver`` fixture): types, bounds, TLS, logins and secrets.

The container uses a self-signed certificate, so every URL that should connect carries the
``trust_server_certificate=true`` opt-in; one test shows the default refuses it. On macOS the
bundled ODBC driver needs ``DYLD_LIBRARY_PATH`` pointing at OpenSSL 3 (set only on the command
line of a local run, never here).
"""

from __future__ import annotations

import datetime as dt
import json
import secrets
import socket
import time
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from support.auth import Outcome, run_main
from support.drivers import require_driver
from support.live_spy import SpyConnection, statements_of
from unit.sources.live.golden_types import TSQL

from contractum.sources import load_dataset
from contractum.sources.live import SampleLimits, gate, typemap
from contractum.sources.live.spec import parse_source

mssql_python = require_driver("mssql_python")
sqlglot = require_driver("sqlglot")

from contractum.sources.live.sqlserver import SqlServerSource  # noqa: E402  (sqlserver extra)

TRUST = "trust_server_certificate=true"
CANARY = f"SqlCanary{secrets.token_hex(6)}"
_GOLDEN = {row.native: row.arrow for row in TSQL}
# Column of dbo.typed -> the golden row its declared type must map like (``m`` is varchar(40)
# and ``i`` decimal(10,0) in the table; the golden table holds varchar(10) and numeric(10,0)).
_TYPED = {
    "a": "tinyint",
    "b": "smallint",
    "c": "int",
    "d": "bigint",
    "e": "bit",
    "f": "float",
    "g": "real",
    "h": "decimal(12,2)",
    "i": "numeric(10,0)",
    "j": "money",
    "k": "smallmoney",
    "l": "nvarchar(max)",
    "m": "varchar(10)",
    "n": "uniqueidentifier",
    "o": "datetime2(7)",
    "p": "datetime",
    "q": "datetimeoffset(7)",
    "r": "date",
    "s": "time(7)",
    "t": "varbinary(max)",
    "u": "xml",
}
_MOMENT = dt.datetime(2024, 1, 2, 3, 4, 5, 123456)
_VALUES = {
    "a": 255,
    "b": -3,
    "c": 7,
    "d": 9000000000,
    "e": True,
    "f": 1.5,
    "g": 2.5,
    "h": Decimal("1234.56"),
    "i": 9999999999,
    "j": Decimal("12.3456"),
    "k": Decimal("1.2500"),
    "l": "héllo",
    "m": "abc",
    "n": "0B6C1F3E-6F8A-4C7B-9A51-2D4E8F9A7C10",
    "o": _MOMENT,
    "p": dt.datetime(2024, 1, 2, 3, 4, 5, 123000),
    "q": dt.datetime(2024, 1, 2, 1, 4, 5, 123456, tzinfo=dt.UTC),
    "r": dt.date(2024, 1, 2),
    "s": dt.time(3, 4, 5, 123456),
    "t": b"\x01\x02",
    "u": None,
}


def _url(server: dict[str, Any], user: str = "reader", query: str = TRUST) -> str:
    base = f"sqlserver://{user}@{server['host']}:{server['port']}/shop"
    return f"{base}?{query}" if query else base


def _contract(tmp_path: Path, table: str, properties: list[dict[str, Any]]) -> Path:
    document = {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": f"shop.{table}",
        "version": "1.0.0",
        "status": "active",
        "schema": [
            {
                "name": table,
                "physicalName": f"dbo.{table}",
                "logicalType": "object",
                "properties": properties,
            }
        ],
    }
    path = tmp_path / "inputs" / f"{table}.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


_ID = [{"name": "id", "logicalType": "integer", "required": True}]
_ORDERS = [
    *_ID,
    {"name": "amount", "logicalType": "number", "required": True},
    {"name": "status", "logicalType": "string", "required": True},
]


@pytest.fixture
def run_cli(
    sqlserver: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Outcome]:
    """Run ``contractum ARGV`` with a SQL Server password in the environment."""
    monkeypatch.setenv("CONTRACTUM_KEYRING", "0")

    def run(*argv: str, password: str | None = None) -> Outcome:
        monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", password or sqlserver["reader_password"])
        return run_main(list(argv), capsys=capsys, monkeypatch=monkeypatch)

    return run


@pytest.fixture
def source(sqlserver: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("CONTRACTUM_KEYRING", "0")
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", sqlserver["reader_password"])
    with SqlServerSource(parse_source(_url(sqlserver))) as opened:
        yield opened


@pytest.fixture
def spies(monkeypatch: pytest.MonkeyPatch) -> list[SpyConnection]:
    """Every connection a source opens, wrapped so its statements are recorded."""
    opened: list[SpyConnection] = []
    real = mssql_python.connect

    def connect(*args: Any, **kwargs: Any) -> SpyConnection:
        opened.append(SpyConnection(real(*args, **kwargs)))
        return opened[-1]

    monkeypatch.setattr(mssql_python, "connect", connect)
    return opened


# --- types ----------------------------------------------------------------------------------------


def test_schema_only_gives_the_golden_types(source: Any) -> None:
    schema = source.schema(source.resolve(["dbo.typed"]))

    expected = {name: _GOLDEN[native] for name, native in _TYPED.items()}
    assert {field.name: field.type for field in schema} == expected
    assert not schema.field("c").nullable
    assert schema.field("u").metadata[typemap.NATIVE_TYPE_KEY] == b"xml"
    assert typemap.read_as_text(schema.field("n")) == "text"


def test_the_sample_gives_the_same_types_and_intact_values(source: Any) -> None:
    ref = source.resolve(["dbo.typed"])

    read = source.read(ref, list(_TYPED), SampleLimits(10, 60))

    assert (read.rows_read, read.partial) == (2, False)
    assert read.table.schema == source.schema(ref)
    first, second = read.table.to_pylist()
    assert first == _VALUES
    assert second == {name: (8 if name == "c" else None) for name in _TYPED}


def test_an_xml_column_is_not_comparable_and_never_stops_the_run(
    run_cli: Callable[..., Outcome], sqlserver: dict[str, Any], tmp_path: Path
) -> None:
    contract = _contract(
        tmp_path,
        "typed",
        [
            {"name": "c", "logicalType": "integer", "required": True},
            {"name": "u", "logicalType": "string"},
        ],
    )
    for extra in ([], ["--schema-only"]):
        outcome = run_cli(
            "test", "--source", _url(sqlserver), "--contract-file", str(contract), "--json", "-",
            "--extra", "allow", *extra,
        )  # fmt: skip

        assert outcome.code == 0, outcome.output
        report = json.loads(outcome.stdout)
        skipped = [check for check in report["checks"] if check["status"] == "skipped"]
        reason = "type not comparable: native type xml (tsql)"
        assert any(reason in json.dumps(check) for check in skipped), skipped
        assert report["summary"]["failed"] == 0


# --- the CLI end to end ---------------------------------------------------------------------------


def test_a_conforming_table_passes_schema_only_and_sample_through_the_cli(
    run_cli: Callable[..., Outcome], sqlserver: dict[str, Any], tmp_path: Path, spies: list[Any]
) -> None:
    contract = str(_contract(tmp_path, "orders", _ORDERS))

    schema_only = run_cli("test", "--source", _url(sqlserver), "--contract-file", contract,
                          "--schema-only")  # fmt: skip
    catalog = [text for spy in spies for text in statements_of(spy)]
    sample = run_cli("test", "--source", _url(sqlserver), "--contract-file", contract,
                     "--json", "-")  # fmt: skip

    assert schema_only.code == 0, schema_only.output
    assert all(" TOP " not in text for text in catalog)
    assert sample.code == 0, sample.output
    report = json.loads(sample.stdout)
    assert report["dataset"]["kind"] == "sqlserver"
    assert report["dataset"]["rows_tested"] == 3
    assert report["dataset"]["source"]["tls"] == (
        "encrypted, server certificate not verified (opt-in)"
    )
    assert statements_of(spies[-1])[-1] == (
        "SELECT TOP 10001 [id], [amount], [status] FROM [dbo].[orders]"
    )


def test_a_type_mismatch_exits_1(
    run_cli: Callable[..., Outcome], sqlserver: dict[str, Any], tmp_path: Path
) -> None:
    properties = [*_ORDERS[:2], {"name": "status", "logicalType": "integer", "required": True}]
    contract = str(_contract(tmp_path, "orders", properties))

    outcome = run_cli("test", "--source", _url(sqlserver), "--contract-file", contract,
                      "--schema-only")  # fmt: skip

    assert outcome.code == 1, outcome.output


@pytest.mark.parametrize(
    ("limit", "rows", "partial", "stop"),
    [("25", 25, False, None), ("24", 24, True, "rows"), ("26", 25, False, None)],
    ids=["exactly-n", "n-minus-one", "n-plus-one"],
)
def test_a_table_of_n_rows_is_a_full_read_at_limit_n_and_partial_below(
    run_cli: Callable[..., Outcome],
    sqlserver: dict[str, Any],
    tmp_path: Path,
    limit: str,
    rows: int,
    partial: bool,
    stop: str | None,
) -> None:
    contract = str(_contract(tmp_path, "t25", _ID))

    outcome = run_cli("test", "--source", _url(sqlserver), "--contract-file", contract,
                      "--limit", limit, "--json", "-")  # fmt: skip

    assert outcome.code == 0, outcome.output
    dataset = json.loads(outcome.stdout)["dataset"]
    assert (dataset["rows_tested"], dataset["partial"]) == (rows, partial)
    assert dataset.get("stop_reason") == stop


# --- bounds ---------------------------------------------------------------------------------------


def test_the_deadline_cuts_a_slow_read_and_keeps_the_rows_read(
    run_cli: Callable[..., Outcome], sqlserver: dict[str, Any], tmp_path: Path
) -> None:
    contract = str(_contract(tmp_path, "slow", _ID))

    started = time.monotonic()
    outcome = run_cli("test", "--source", _url(sqlserver), "--contract-file", contract,
                      "--limit", "100000", "--timeout", "2", "--json", "-")  # fmt: skip
    elapsed = time.monotonic() - started

    assert outcome.code == 0, outcome.output
    assert elapsed < 10
    dataset = json.loads(outcome.stdout)["dataset"]
    assert dataset["stop_reason"] == "timeout"
    assert 0 < dataset["rows_tested"] <= 20000
    assert "warning: the read stopped at the time limit after" in outcome.stderr


def test_a_statement_that_sends_no_row_ends_at_the_timeout(
    run_cli: Callable[..., Outcome], sqlserver: dict[str, Any], tmp_path: Path
) -> None:
    contract = str(_contract(tmp_path, "stuck", _ID))

    started = time.monotonic()
    outcome = run_cli("test", "--source", _url(sqlserver), "--contract-file", contract,
                      "--timeout", "2")  # fmt: skip
    elapsed = time.monotonic() - started

    assert outcome.code == 2, outcome.output
    assert elapsed < 10
    assert "sent no row within 2 seconds" in outcome.stderr


def test_the_connection_is_usable_after_a_deadline(source: Any) -> None:
    cut = source.read(source.resolve(["dbo.slow"]), ["id"], SampleLimits(100_000, 1))
    whole = source.read(source.resolve(["dbo.t25"]), ["id"], SampleLimits(100, 60))

    assert cut.stop_reason == "timeout"
    assert cut.rows_read > 0
    assert (whole.rows_read, whole.partial) == (25, False)


# --- TLS, logins and secrets ----------------------------------------------------------------------


def test_the_default_tls_refuses_the_self_signed_certificate(
    run_cli: Callable[..., Outcome], sqlserver: dict[str, Any]
) -> None:
    outcome = run_cli("source", "test", _url(sqlserver, query=""))

    assert outcome.code == 2
    lines = outcome.stdout.splitlines()
    assert lines[0].startswith("connect: failed (cannot connect to SQL Server")
    assert "certificate verify failed" in lines[0]
    assert lines[1:] == ["sign-in: not run", "structure: not run"]


def test_the_read_only_login_with_an_awkward_password_passes_every_step(
    run_cli: Callable[..., Outcome], sqlserver: dict[str, Any], spies: list[Any]
) -> None:
    outcome = run_cli("source", "test", _url(sqlserver), "--table", "dbo.orders")

    assert outcome.code == 0, outcome.output
    lines = outcome.stdout.splitlines()
    assert lines[1] == "sign-in: ok (reader)"
    assert lines[2] == "structure: ok (table dbo.orders, 3 columns)"
    texts = [text for spy in spies for text in statements_of(spy)]
    assert texts
    assert all(" TOP " not in text for text in texts)


def test_a_login_without_permission_fails_the_structure_step_as_read_access(
    run_cli: Callable[..., Outcome], sqlserver: dict[str, Any]
) -> None:
    outcome = run_cli(
        "source", "test", _url(sqlserver, user="nobody"), "--table", "dbo.orders",
        password=sqlserver["nobody_password"],
    )  # fmt: skip

    assert outcome.code == 2
    lines = outcome.stdout.splitlines()
    assert lines[1] == "sign-in: ok (nobody)"
    assert lines[2].startswith("structure: failed (no table or view named 'dbo.orders'")
    assert "grant it SELECT on the table (for example through db_datareader)" in outcome.stderr


def test_a_wrong_password_fails_the_sign_in_and_never_echoes_it(
    run_cli: Callable[..., Outcome],
    sqlserver: dict[str, Any],
    assert_no_secret: Callable[..., None],
) -> None:
    outcome = run_cli("source", "test", _url(sqlserver), password=CANARY)

    assert outcome.code == 2
    lines = outcome.stdout.splitlines()
    assert lines[1].startswith("sign-in: failed (cannot sign in to SQL Server")
    assert "Login failed for user" in lines[1]
    assert "hint: check the user name; set CONTRACTUM_SOURCE_PASSWORD" in outcome.stderr
    assert_no_secret(outcome.output, CANARY)


def test_the_canary_appears_in_no_output_or_file(
    run_cli: Callable[..., Outcome],
    sqlserver: dict[str, Any],
    tmp_path: Path,
    assert_no_secret: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CONTRACTUM_DEBUG", "1")
    contract = str(_contract(tmp_path, "orders", _ORDERS))
    with socket.create_server(("127.0.0.1", 0)) as closed:
        free_port = closed.getsockname()[1]
    sources = {
        "wrong-password": _url(sqlserver),
        "unreachable": f"sqlserver://reader@127.0.0.1:{free_port}/shop?{TRUST}",
        "tls-failure": _url(sqlserver, query=""),
    }
    for name, url in sources.items():
        report = tmp_path / f"{name}.json"
        outcome = run_cli("test", "--source", url, "--contract-file", contract,
                          f"--json={report}", password=CANARY)  # fmt: skip

        assert outcome.code == 2, (name, outcome.output)
        assert_no_secret(outcome.output, CANARY)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert CANARY not in path.read_bytes().decode("utf-8", "replace"), path


def test_a_hostile_table_name_finds_nothing_and_changes_nothing(
    run_cli: Callable[..., Outcome], sqlserver: dict[str, Any], tmp_path: Path
) -> None:
    contract = str(_contract(tmp_path, "orders", _ORDERS))

    outcome = run_cli("test", "--source", _url(sqlserver), "--contract-file", contract,
                      "--table", "orders; DROP TABLE orders")  # fmt: skip

    assert outcome.code == 2
    assert "no table or view named" in outcome.stderr
    with SqlServerSource(parse_source(_url(sqlserver))) as live:
        assert live.read(live.resolve(["dbo.orders"]), ["id"], SampleLimits(10, 60)).rows_read == 3


def test_every_statement_of_a_run_passes_the_gate(
    sqlserver: dict[str, Any], spies: list[SpyConnection], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONTRACTUM_KEYRING", "0")
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", sqlserver["reader_password"])
    with SqlServerSource(parse_source(_url(sqlserver))) as live:
        loaded = load_dataset(live, object_name="dbo.ORDERS", columns=["id"])

    # The default collation is case-insensitive, so the exact lookup already finds dbo.orders.
    templates = ["mssql.resolve", "mssql.columns", "mssql.sample"]
    (spy,) = spies
    assert len(spy.statements) == len(templates)
    for template_id, text in zip(templates, statements_of(spy), strict=True):
        gate.check(gate.Statement(template_id, "tsql", text))
    assert loaded.table.column("id").to_pylist() == [1, 2, 3]
