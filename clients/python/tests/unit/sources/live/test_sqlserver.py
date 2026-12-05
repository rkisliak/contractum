"""The SQL Server adapter without a server: connection string, Entra sign-in, TLS, errors, reads.

``SqlServerSource`` gets a fake mssql-python connection through its ``connect`` factory, wrapped
in the ``SpyConnection`` from ``support.live_spy``. The fake answers only the adapter's registered
statement texts from an in-memory catalog (any other text fails the test), so the spy's record is
the full list of what the adapter would send. azure-identity is replaced by fake credentials, so
no token is ever requested and no credential cache or keychain is read.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pytest
from support.drivers import require_driver
from support.live_spy import SpyConnection, statements_of

from contractum.errors import DataLoadError, SourceError, UsageError
from contractum.sources import load_dataset
from contractum.sources.live import CONNECTORS, SampleLimits, TableRef, gate, typemap
from contractum.sources.live.credentials import SecretValues
from contractum.sources.live.spec import SourceSpec, TlsOptions, parse_source
from contractum.sources.live.sqlbase import cast_to_schema

require_driver("mssql_python")
sqlglot = require_driver("sqlglot")

from contractum.sources.live import sqlserver as ms  # noqa: E402  (needs the sqlserver extra)

CANARY = "mssql-canary-Zk7Qp2Lw"
AWKWARD = "a;b}c{=d e"
_URL = "sqlserver://reader@db.example:1433/shop"


# --- a minimal ODBC connection-string parser (MS-ODBCSTR), to check the escaping ------------------


def _parse_odbc(text: str) -> dict[str, str]:
    """``key=value;`` pairs; a value in braces may hold anything, ``}}`` is one ``}``."""
    pairs: dict[str, str] = {}
    index = 0
    while index < len(text):
        equals = text.index("=", index)
        key = text[index:equals].strip()
        index = equals + 1
        if text[index : index + 1] == "{":
            index += 1
            value: list[str] = []
            while True:
                char = text[index]
                if char == "}":
                    if text[index + 1 : index + 2] == "}":
                        value.append("}")
                        index += 2
                        continue
                    index += 1
                    break
                value.append(char)
                index += 1
            pairs[key] = "".join(value)
        else:
            end = text.find(";", index)
            end = len(text) if end < 0 else end
            pairs[key] = text[index:end]
            index = end
        assert key not in ("",)
        if index < len(text):
            assert text[index] == ";", f"junk after the value of {key}"
            index += 1
    return pairs


def _spec(**changes: Any) -> SourceSpec:
    values: dict[str, Any] = {
        "kind": "sqlserver",
        "host": "db.example",
        "port": 1433,
        "database": "shop",
        "username": "reader",
    }
    values.update(changes)
    return SourceSpec(**values)


@pytest.fixture(autouse=True)
def _no_ambient_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTRACTUM_KEYRING", "0")
    for name in (
        "CONTRACTUM_SOURCE_PASSWORD",
        "CONTRACTUM_SOURCE_CLIENT_SECRET",
        "AZURE_CLIENT_SECRET",
        "AZURE_CLIENT_CERTIFICATE_PASSWORD",
        "AZURE_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)


# --- connection string ----------------------------------------------------------------------------


def test_a_sql_login_braces_every_value_and_keeps_the_secure_defaults() -> None:
    text = ms.connection_string(_spec(), SecretValues(password=AWKWARD))

    assert text.startswith("Server={tcp:db.example,1433};Database={shop};")
    assert "Encrypt=yes;TrustServerCertificate=no;ApplicationIntent=ReadOnly;" in text
    assert text.endswith("UID={reader};PWD={a;b}}c{=d e}")
    assert _parse_odbc(text) == {
        "Server": "tcp:db.example,1433",
        "Database": "shop",
        "Encrypt": "yes",
        "TrustServerCertificate": "no",
        "ApplicationIntent": "ReadOnly",
        "UID": "reader",
        "PWD": AWKWARD,
    }


@pytest.mark.parametrize(
    "password",
    [AWKWARD, "}", "}}", "{", ";Encrypt=no", "x};Encrypt=no;PWD={y", " lead and trail ", "=;="],
)
def test_no_password_can_change_another_keyword(password: str) -> None:
    pairs = _parse_odbc(ms.connection_string(_spec(), SecretValues(password=password)))

    assert pairs["PWD"] == password
    assert pairs["Encrypt"] == "yes"
    assert pairs["TrustServerCertificate"] == "no"
    assert len(pairs) == 7


def test_a_database_or_user_name_with_odbc_characters_stays_one_value() -> None:
    spec = _spec(database="sh;op}x", username="re{ad}er")

    pairs = _parse_odbc(ms.connection_string(spec, SecretValues(password="p")))

    assert (pairs["Database"], pairs["UID"]) == ("sh;op}x", "re{ad}er")


def test_an_ipv6_host_is_bracketed() -> None:
    text = ms.connection_string(_spec(host="::1"), SecretValues(password="p"))

    assert _parse_odbc(text)["Server"] == "tcp:[::1],1433"


def test_a_nul_character_is_refused() -> None:
    spec = _spec()
    secrets = SecretValues(password="a\x00b")
    with pytest.raises(UsageError, match="NUL"):
        ms.connection_string(spec, secrets)


def test_trust_server_certificate_flips_only_that_keyword() -> None:
    plain = _parse_odbc(ms.connection_string(_spec(), SecretValues(password="p")))
    trusted_spec = _spec(tls=TlsOptions(trust_server_certificate=True))
    trusted = _parse_odbc(ms.connection_string(trusted_spec, SecretValues(password="p")))

    assert {key for key in plain if plain[key] != trusted[key]} == {"TrustServerCertificate"}
    assert trusted["TrustServerCertificate"] == "yes"
    assert ms.tls_posture(trusted_spec) == "encrypted, server certificate not verified (opt-in)"
    assert ms.tls_posture(_spec()) == "encrypted, server certificate verified"


def test_the_url_reaches_the_connection_string() -> None:
    spec = parse_source(f"{_URL}?trust_server_certificate=true")

    pairs = _parse_odbc(ms.connection_string(spec, SecretValues()))

    assert pairs["TrustServerCertificate"] == "yes"
    assert pairs["PWD"] == ""


# --- Entra sign-in --------------------------------------------------------------------------------


@dataclass
class _Credential:
    args: tuple[Any, ...]
    closed: bool = False

    def get_token(self, *scopes: str) -> Any:  # the fake driver never asks for a token
        raise AssertionError("no token is requested in unit tests")

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def identity(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Fake azure.identity: records each credential it builds."""
    built: list[tuple[str, _Credential]] = []

    def client_secret(tenant: str, client: str, secret: str) -> _Credential:
        built.append(("ClientSecretCredential", _Credential((tenant, client, secret))))
        return built[-1][1]

    def default() -> _Credential:
        built.append(("DefaultAzureCredential", _Credential(())))
        return built[-1][1]

    fake = SimpleNamespace(
        ClientSecretCredential=client_secret, DefaultAzureCredential=default, built=built
    )
    monkeypatch.setattr(ms, "_azure_identity", lambda: fake)
    return fake


def test_entra_sp_passes_a_client_secret_credential_and_no_secret_in_the_string(
    identity: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_CLIENT_SECRET", CANARY)
    calls: list[tuple[str, dict[str, Any]]] = []
    url = "sqlserver://db.example/shop?auth=entra-sp&tenant_id=t-1&client_id=c-2"

    source = ms.SqlServerSource(
        parse_source(url), connect=lambda text, **kw: calls.append((text, kw)) or _FakeConn()
    )
    source.open()

    ((text, kwargs),) = calls
    assert identity.built[0][0] == "ClientSecretCredential"
    assert identity.built[0][1].args == ("t-1", "c-2", CANARY)
    assert kwargs == {"timeout": 30, "token_provider": identity.built[0][1]}
    assert CANARY not in text
    assert not {"UID", "PWD", "Authentication"} & set(_parse_odbc(text))
    assert source.descriptor.auth == "entra-sp"
    source.close()
    assert identity.built[0][1].closed


def test_a_password_with_a_closing_brace_is_masked_as_the_connection_string_holds_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    password = f"{CANARY}}}tail"
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", password)
    adapter = ms.SqlServerAdapter(parse_source(_URL), connect=lambda text, **kw: _FakeConn())
    held = ms.connection_string(parse_source(_URL), adapter._secrets)

    # A driver message quoting the value without its key is masked by the registered forms.
    cleaned = adapter.redactor.clean(f"login failed near {held.split('PWD=')[1]}")

    assert "}}tail" in held
    assert CANARY not in cleaned
    assert "tail" not in cleaned


def test_entra_default_uses_the_default_credential_and_masks_its_variables(
    identity: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_CLIENT_SECRET", CANARY)
    calls: list[dict[str, Any]] = []
    adapter = ms.SqlServerAdapter(
        parse_source("sqlserver://db.example/shop?auth=entra-default"),
        connect=lambda text, **kw: calls.append(kw) or _FakeConn(),
    )

    adapter.connect()

    assert identity.built[0][0] == "DefaultAzureCredential"
    assert calls[0]["token_provider"] is identity.built[0][1]
    assert adapter.redactor.clean(f"boom {CANARY}") == "boom ***"
    assert adapter.user is None
    assert "az login" in adapter.sign_in_hint()


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("sqlserver://db.example/shop", "needs a user name"),
        ("sqlserver://db.example/shop?auth=entra-sp&client_id=c", "needs tenant_id and client_id"),
        ("sqlserver://db.example/shop?auth=entra-sp&tenant_id=t&client_id=c", "client secret"),
        ("sqlserver://u@db.example/shop?auth=entra-default", "takes no user name"),
        ("sqlserver://u@db.example/shop?client_id=c", "takes no tenant_id or client_id"),
    ],
)
def test_a_sign_in_that_cannot_work_is_refused_before_connecting(url: str, message: str) -> None:
    with pytest.raises(UsageError, match=message):
        ms.SqlServerAdapter(parse_source(url), connect=_never)


def test_sql_without_the_extra_names_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def no_mssql(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in ("mssql_python", "azure"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_mssql)
    from contractum.errors import ExtraNotInstalledError

    with pytest.raises(ExtraNotInstalledError, match="sqlserver"):
        ms._mssql()
    with pytest.raises(ExtraNotInstalledError, match="sqlserver"):
        ms._azure_identity()


def test_the_connector_is_registered() -> None:
    assert CONNECTORS["sqlserver"] == "contractum.sources.live.sqlserver:SqlServerSource"


# --- connect errors -------------------------------------------------------------------------------


def _never(*args: Any, **kwargs: Any) -> Any:  # must not be called
    raise AssertionError("connect must not be called")


def _failing(message: str) -> Callable[..., Any]:
    import mssql_python

    def connect(text: str, **kwargs: Any) -> Any:
        raise mssql_python.OperationalError(driver_error="Connection failed", ddbc_error=message)

    return connect


def _open_with(monkeypatch: pytest.MonkeyPatch, connect: Callable[..., Any]) -> SourceError:
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", CANARY)
    source = ms.SqlServerSource(parse_source(_URL), connect=connect)
    with pytest.raises(SourceError) as caught:
        source.open()
    return caught.value


def test_missing_driver_libraries_stop_with_the_install_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = _open_with(
        monkeypatch, _failing("Failed to load the driver. Please read the documentation")
    )

    assert error.code == "driver-libraries"
    assert error.hint == ms.PREFLIGHT_HINT
    assert error.__cause__ is None
    assert error.__context__ is None
    for command in (
        "apt-get install libltdl7 libkrb5-3 libgssapi-krb5-2",
        "dnf install libtool-ltdl krb5-libs",
        "apk add libtool krb5-libs",
        "macOS 15",
        "openssl@3",
    ):
        assert command in ms.PREFLIGHT_HINT


def test_a_macos_openssl_failure_gets_the_same_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    error = _open_with(monkeypatch, _failing("SSL Provider: [OpenSSL library could not be loaded"))

    assert error.code == "driver-libraries"


def test_a_refused_login_is_the_sign_in_step(monkeypatch: pytest.MonkeyPatch) -> None:
    error = _open_with(
        monkeypatch, _failing(f"[SQL Server]Login failed for user 'reader'. {CANARY}")
    )

    assert error.code == "sign-in"
    assert CANARY not in str(error)
    assert "CONTRACTUM_SOURCE_PASSWORD" in (error.hint or "")


def test_another_failure_is_the_connect_step(monkeypatch: pytest.MonkeyPatch) -> None:
    error = _open_with(monkeypatch, _failing("TCP Provider: Error code 0x2726"))

    assert error.code == "connect"
    assert str(error).startswith("cannot connect to SQL Server")


def test_an_entra_token_failure_is_the_sign_in_step(identity: SimpleNamespace) -> None:
    class ClientAuthenticationError(Exception):
        pass

    def connect(text: str, **kwargs: Any) -> Any:
        raise ClientAuthenticationError("invalid client")

    source = ms.SqlServerSource(
        parse_source("sqlserver://db.example/shop?auth=entra-default"), connect=connect
    )
    with pytest.raises(SourceError) as caught:
        source.open()

    assert caught.value.code == "sign-in"


# --- a fake catalog behind a fake connection ------------------------------------------------------

_INT = ("int", None, 10, 0, None)


@dataclass
class _Relation:
    schema: str
    name: str
    object_id: int
    columns: list[tuple[str, tuple[Any, ...], bool]] = field(
        default_factory=lambda: [
            ("id", _INT, False),
            ("amount", ("float", None, 53, None, None), True),
        ]
    )
    batches: list[pa.RecordBatch] = field(
        default_factory=lambda: [
            pa.record_batch({"id": pa.array([1, 2, 3], pa.int32()), "amount": [1.5, 2.5, 3.5]})
        ]
    )


class _Reader:
    """Like mssql-python's Arrow reader: ``close()`` from another thread ends the batches."""

    def __init__(self, batches: list[pa.RecordBatch], stall_after: int | None) -> None:
        self._batches = batches
        self._stall_after = stall_after
        self.closed = threading.Event()

    def __iter__(self) -> Iterator[pa.RecordBatch]:
        for index, batch in enumerate(self._batches):
            if self._stall_after is not None and index >= self._stall_after:
                self.closed.wait(5)
                return
            if self.closed.is_set():
                return
            yield batch

    def close(self) -> None:
        self.closed.set()


class _Catalog:
    def __init__(self, *relations: _Relation, stall_after: int | None = None) -> None:
        self.relations = list(relations)
        self.stall_after = stall_after
        self.readers: list[_Reader] = []
        # sys.columns rows of a catalog export: schema, table, column, type, max_length in bytes,
        # precision, scale, is_nullable and the MS_Description text (None without one).
        self.export_rows: list[tuple[Any, ...]] = []

    def answer(self, text: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if text == ms._CATALOG_IN_SCHEMA:
            return [row for row in self.export_rows if row[0] == params[0]]
        if text == ms._CATALOG_ANY_SCHEMA:
            return list(self.export_rows)
        if text == ms._RESOLVE_IN_SCHEMA:
            name, schema = params
            return [_row(r) for r in self.relations if (r.name, r.schema) == (name, schema)]
        if text == ms._RESOLVE_ANY_SCHEMA:
            return [_row(r) for r in self.relations if r.name == params[0]]
        if text == ms._NAMES_IN_SCHEMA:
            return [_row(r) for r in self.relations if r.schema == params[0]]
        if text == ms._NAMES_ANY_SCHEMA:
            return [_row(r) for r in self.relations]
        if text == ms._TABLES:
            return sorted((r.name,) for r in self.relations if r.schema == params[0])
        if text == ms._COLUMNS:
            matches = [r for r in self.relations if (r.schema, r.name) == params]
            return [
                (name, *parts, "YES" if nullable else "NO")
                for rel in matches
                for name, parts, nullable in rel.columns
            ]
        raise AssertionError(f"unexpected statement: {text}")

    def reader(self, text: str) -> _Reader:
        tree = sqlglot.parse_one(text, read="tsql")
        assert type(tree).__name__ == "Select", f"unexpected statement: {text}"
        table = tree.find(sqlglot.exp.Table)
        (rel,) = [r for r in self.relations if (r.schema, r.name) == (table.db, table.name)]
        picked = [expression.name for expression in tree.expressions]
        limit = int(tree.args["limit"].expression.name)
        batches = [batch.select(picked) for batch in rel.batches]
        kept: list[pa.RecordBatch] = []
        left = limit
        for batch in batches:
            kept.append(batch.slice(0, left))
            left -= kept[-1].num_rows
        self.readers.append(_Reader(kept, self.stall_after))
        return self.readers[-1]


def _row(rel: _Relation) -> tuple[str, str, int]:
    return (rel.schema, rel.name, rel.object_id)


class _FakeCursor:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn
        self._rows: list[tuple[Any, ...]] = []
        self._text = ""
        self.timeout = conn.timeout
        self.closed = False

    def execute(self, text: str, *params: Any) -> None:
        assert len(params) <= 1, "parameters come as one tuple"
        self._text = text
        if text.startswith("SELECT TOP"):
            assert params == ()
            return
        self._rows = self._conn.catalog.answer(text, tuple(params[0]) if params else ())

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def arrow_reader(self, batch_size: int) -> _Reader:
        assert batch_size == ms.FETCH_BATCH
        return self._conn.catalog.reader(self._text)

    def close(self) -> None:
        self.closed = True


class _FakeConn:
    def __init__(self, catalog: _Catalog | None = None) -> None:
        self.catalog = catalog or _Catalog()
        self.timeout = 0
        self.cursors: list[_FakeCursor] = []
        self.rollbacks = 0
        self.closed = False

    def cursor(self) -> _FakeCursor:
        self.cursors.append(_FakeCursor(self))
        return self.cursors[-1]

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


_ORDERS = _Relation("dbo", "orders", 101)


@pytest.fixture
def open_source(monkeypatch: pytest.MonkeyPatch) -> Callable[..., tuple[Any, SpyConnection]]:
    """Open a SqlServerSource on a fake catalog; return it with the spy that records its SQL."""
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", CANARY)

    def open_(*relations: _Relation, stall_after: int | None = None) -> tuple[Any, SpyConnection]:
        spy = SpyConnection(_FakeConn(_Catalog(*relations, stall_after=stall_after)))
        given: list[tuple[str, dict[str, Any]]] = []

        def connect(text: str, **kwargs: Any) -> SpyConnection:
            given.append((text, kwargs))
            return spy

        source = ms.SqlServerSource(parse_source(_URL), connect=connect)
        assert given == []  # the connection opens on first use
        source.open()
        assert _parse_odbc(given[0][0])["PWD"] == CANARY
        assert given[0][1] == {"timeout": 30}
        assert spy.wrapped.timeout == 600
        return source, spy

    return open_


_HOSTILE = [
    pytest.param("orders; DROP TABLE x", id="stacked-drop"),
    pytest.param("orders]; DROP TABLE x; --", id="bracket-escape"),
    pytest.param("[orders", id="unclosed-bracket"),
    pytest.param("a.b.c.d", id="four-parts"),
    pytest.param("x" * 200, id="over-long"),
    pytest.param("x\x00y", id="nul"),
    pytest.param("'; EXEC xp_cmdshell 'dir'; --", id="quote-escape"),
    pytest.param("orders\u202e", id="bidi-override"),
]


@pytest.mark.parametrize("candidate", _HOSTILE)
def test_a_hostile_name_never_reaches_a_statement(
    open_source: Callable[..., tuple[Any, SpyConnection]], candidate: str
) -> None:
    source, spy = open_source(_ORDERS)

    with pytest.raises((UsageError, SourceError)) as caught:
        source.resolve([candidate])

    if isinstance(caught.value, SourceError):
        assert caught.value.code == "not-found"
        assert "db_datareader" in (caught.value.hint or "")
    assert set(statements_of(spy)) <= {ms._RESOLVE_ANY_SCHEMA, ms._NAMES_ANY_SCHEMA}
    assert all(candidate not in text for text in statements_of(spy))


def test_a_hostile_name_goes_to_the_catalog_only_as_a_bound_parameter(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)

    with pytest.raises(SourceError, match="no table or view named"):
        source.resolve(["dbo.orders; DROP TABLE x"])

    assert spy.statements[0] == (ms._RESOLVE_IN_SCHEMA, ("orders; DROP TABLE x", "dbo"))


def test_a_catalog_table_with_a_hostile_name_is_quoted_as_one_identifier(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    hostile = "x]; DROP TABLE orders; --"
    source, spy = open_source(_Relation("dbo", hostile, 7))

    ref = source.resolve([f"[{hostile.replace(']', ']]')}]"])
    result = source.read(ref, ["id"], SampleLimits(5, 60))

    sample = statements_of(spy)[-1]
    assert sample == "SELECT TOP 6 [id] FROM [dbo].[x]]; DROP TABLE orders; --]"
    tree = sqlglot.parse_one(sample, read="tsql")
    assert [table.name for table in tree.find_all(sqlglot.exp.Table)] == [hostile]
    assert result.table.column("id").to_pylist() == [1, 2, 3]


def test_schema_only_sends_only_catalog_statements(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)

    loaded = load_dataset(source, object_name="orders", schema_only=True)

    assert loaded.schema.names == ["id", "amount"]
    assert loaded.schema.field("id").type == pa.int32()
    assert not loaded.schema.field("id").nullable
    assert statements_of(spy) == [ms._RESOLVE_ANY_SCHEMA, ms._COLUMNS]
    for text in statements_of(spy):
        tree = sqlglot.parse_one(text, read="tsql")
        assert {table.db for table in tree.find_all(sqlglot.exp.Table)} <= {
            "sys",
            "INFORMATION_SCHEMA",
        }


def test_every_statement_uses_a_fresh_cursor_and_is_rolled_back(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)

    loaded = load_dataset(source, object_name="ORDERS", columns=["amount", "id"], ignore_case=True)

    templates = ["mssql.resolve", "mssql.names", "mssql.columns", "mssql.sample"]
    for template_id, text in zip(templates, statements_of(spy), strict=True):
        gate.check(gate.Statement(template_id, "tsql", text))
    assert statements_of(spy)[-1] == "SELECT TOP 10001 [amount], [id] FROM [dbo].[orders]"
    assert loaded.table.column_names == ["amount", "id"]
    conn = spy.wrapped
    assert len(conn.cursors) == 4
    assert all(cursor.closed for cursor in conn.cursors)
    assert conn.rollbacks == 4
    # Every statement, catalog lookups included, has the --timeout plus the grace as its query
    # timeout (the default 60 s here), not only the 600 s backstop.
    assert [cursor.timeout for cursor in conn.cursors] == [62, 62, 62, 62]


def test_a_structure_check_bounds_its_catalog_statements(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)

    result = source.probe("orders", timeout=5)

    assert result.ok
    assert result.stages[2].detail == "table dbo.orders, 2 columns"
    assert [cursor.timeout for cursor in spy.wrapped.cursors] == [7, 7]
    assert source.probe(timeout=3).tables == ("orders",)


def test_a_table_whose_columns_the_login_cannot_see_fails_as_read_access(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, _ = open_source(_Relation("dbo", "hidden", 5, columns=[]))

    result = source.probe("hidden")

    assert not result.ok
    assert result.stages[2].detail == "the login cannot read the columns of dbo.hidden"
    assert "db_datareader" in (result.stages[2].hint or "")


def test_the_client_deadline_closes_a_stalled_read_and_keeps_the_rows(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    batches = [pa.record_batch({"id": pa.array([n], pa.int32())}) for n in range(1, 4)]
    source, spy = open_source(
        _Relation("dbo", "slow", 9, columns=[("id", _INT, False)], batches=batches),
        stall_after=2,
    )
    ref = source.resolve(["slow"])

    started = time.monotonic()
    result = source.read(ref, ["id"], SampleLimits(100, 1))

    assert time.monotonic() - started < 4
    assert (result.rows_read, result.partial, result.stop_reason) == (2, True, "timeout")
    assert spy.wrapped.catalog.readers[0].closed.is_set()


def test_a_cancel_before_the_first_row_is_a_timeout(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    batches = [pa.record_batch({"id": pa.array([1], pa.int32())})]
    source, _ = open_source(
        _Relation("dbo", "stuck", 9, columns=[("id", _INT, False)], batches=batches),
        stall_after=0,
    )

    ref = source.resolve(["stuck"])
    limits = SampleLimits(100, 1)
    with pytest.raises(SourceError, match="sent no row within 1 seconds") as caught:
        source.read(ref, ["id"], limits)

    assert caught.value.code == "timeout"


def test_a_query_timeout_names_the_statement_timeout() -> None:
    adapter = ms.SqlServerAdapter(_spec(), connect=_never)
    adapter.limit_statements(10)

    assert adapter.is_cancelled(Exception("Driver Error: Timeout expired; Query timeout expired"))
    assert adapter.is_cancelled(Exception("Operation canceled"))
    assert not adapter.is_cancelled(Exception("Invalid object name"))
    assert adapter.statement_timeout == 12


def test_a_cancel_between_execute_and_the_reader_ends_the_read() -> None:
    adapter = ms.SqlServerAdapter(_spec(), connect=_never)
    adapter.cancel()  # nothing to close yet: only the flag is set

    with pytest.raises(ms._Cancelled):
        adapter._track(object())


# --- types ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "text"),
    [
        (("nvarchar", -1, None, None, None), "nvarchar(max)"),
        (("varchar", 40, None, None, None), "varchar(40)"),
        (("varbinary", -1, None, None, None), "varbinary(max)"),
        (("decimal", None, 12, 2, None), "decimal(12,2)"),
        (("numeric", None, 10, 0, None), "numeric(10,0)"),
        (("float", None, 53, None, None), "float(53)"),
        (("real", None, 24, None, None), "real"),
        (("datetime2", None, None, None, 7), "datetime2(7)"),
        (("datetimeoffset", None, None, None, 7), "datetimeoffset(7)"),
        (("time", None, None, None, 7), "time(7)"),
        (("datetime", None, None, None, 3), "datetime"),
        (("money", None, 19, 4, None), "money"),
        (("int", None, 10, 0, None), "int"),
        (("xml", -1, None, None, None), "xml"),
        (("uniqueidentifier", None, None, None, None), "uniqueidentifier"),
        (("ntext", 1073741823, None, None, None), "ntext"),
    ],
)
def test_catalog_rows_become_the_type_text_the_type_map_reads(
    row: tuple[Any, ...], text: str
) -> None:
    assert ms.type_text(*row) == text


def test_driver_batches_are_cast_to_the_catalog_types() -> None:
    catalog = {
        "i": "decimal(10,0)",
        "s": "nvarchar(max)",
        "t": "time(7)",
        "z": "datetimeoffset(7)",
        "d": "datetime2(7)",
        "u": "uniqueidentifier",
        "b": "varbinary(max)",
        "x": "xml",
    }
    fields = [
        typemap.mapping("tsql", native).field(name, True, "tsql")
        for name, native in catalog.items()
    ]
    moment = dt.datetime(2024, 1, 2, 1, 4, 5, 123456, tzinfo=dt.UTC)
    batch = pa.record_batch(
        {
            "i": pa.array([Decimal("9999999999")], pa.decimal128(10, 0)),
            "s": pa.array(["héllo"], pa.large_string()),
            "t": pa.array([dt.time(3, 4, 5, 123456)], pa.time64("ns")),
            "z": pa.array([moment], pa.timestamp("us", tz="+00:00")),
            "d": pa.array([moment.replace(tzinfo=None)], pa.timestamp("ns")),
            "u": pa.array(["0B6C1F3E-6F8A-4C7B-9A51-2D4E8F9A7C10"], pa.large_string()),
            "b": pa.array([b"\x01"], pa.large_binary()),
            "x": pa.array(["<a/>"], pa.large_string()),
        }
    )

    table = cast_to_schema(batch, pa.schema(fields))

    assert table.schema == pa.schema(fields)
    assert table.to_pylist() == [
        {
            "i": 9999999999,
            "s": "héllo",
            "t": dt.time(3, 4, 5, 123456),
            "z": moment,
            "d": moment.replace(tzinfo=None),
            "u": "0B6C1F3E-6F8A-4C7B-9A51-2D4E8F9A7C10",
            "b": b"\x01",
            "x": None,
        }
    ]


def test_a_value_that_does_not_fit_its_catalog_type_is_a_data_load_error() -> None:
    field_ = typemap.mapping("tsql", "int").field("n", True, "tsql")
    batch = pa.record_batch({"n": pa.array(["not a number"], pa.large_string())})

    with pytest.raises(DataLoadError, match="column 'n'"):
        cast_to_schema(batch, pa.schema([field_]))


def test_a_batch_with_other_columns_is_refused() -> None:
    batch = pa.record_batch({"a": [1], "b": [2]})
    schema = pa.schema([pa.field("a", pa.int64())])
    with pytest.raises(DataLoadError, match="do not match"):
        cast_to_schema(batch, schema)


def test_the_sample_text_quotes_every_identifier() -> None:
    ref = TableRef(("sa]les", "or ders"), "x")

    text = ms.sample_text(ref, [pa.field("a]b", pa.int64())], 3)

    assert text == "SELECT TOP 3 [a]]b] FROM [sa]]les].[or ders]"


def test_the_docs_repeat_every_command_of_the_preflight_hint() -> None:
    from pathlib import Path

    docs = Path(__file__).resolve().parents[6] / "docs" / "user" / "live-sources.md"
    text = docs.read_text(encoding="utf-8")
    commands = [
        "apt-get install libltdl7 libkrb5-3 libgssapi-krb5-2",
        "dnf install libtool-ltdl krb5-libs",
        "apk add libtool krb5-libs",
        "brew install openssl@3",
        'DYLD_LIBRARY_PATH="$(brew --prefix openssl@3)/lib"',
        "macOS 15 or newer and OpenSSL 3",
    ]
    for command in commands:
        assert command in ms.PREFLIGHT_HINT, command
        assert command in text, command


def test_the_adapter_edges_without_a_server(
    identity: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_CLIENT_SECRET", CANARY)
    with pytest.raises(UsageError, match="needs a host and a database"):
        ms.SqlServerAdapter(SourceSpec(kind="sqlserver", host="db.example"), connect=_never)
    adapter = ms.SqlServerAdapter(_spec(), connect=_never)

    assert repr(adapter) == "SqlServerAdapter('db.example', 'shop')"
    assert adapter.is_cancelled(ms._Cancelled("x"))
    with pytest.raises(UsageError, match="not open"):
        adapter._connection()
    adapter.close()  # never opened: nothing to close
    entra = ms.SqlServerAdapter(
        _spec(username=None, auth="entra-sp", tenant_id="t", client_id="c"), connect=_never
    )
    assert entra.user == "c"
    assert entra.sign_in_hint().startswith("check tenant_id and client_id; set ")


def test_a_sample_that_ends_before_its_reader_opens_closes_the_cursor() -> None:
    conn = _FakeConn()
    adapter = ms.SqlServerAdapter(_spec(), connect=lambda text, **kw: conn)
    adapter.connect()
    cursor = conn.cursor()

    adapter._end_sample(cursor)

    assert cursor.closed
    assert conn.rollbacks == 1


def test_the_real_azure_identity_module_loads() -> None:
    require_driver("azure.identity")

    assert hasattr(ms._azure_identity(), "ClientSecretCredential")


# --- catalog export -----------------------------------------------------------------------------

_EXPORT_ROWS = [
    ("dbo", "customers", "customer_id", "bigint", 8, 19, 0, False, "Customer key"),
    ("dbo", "customers", "email", "nvarchar", 640, 0, 0, True, None),
    ("dbo", "customers", "notes", "nvarchar", -1, 0, 0, True, None),
    ("dbo", "customers", "balance", "decimal", 9, 12, 2, False, None),
    ("dbo", "customers", "seen_at", "datetime2", 8, 27, 3, True, None),
    ("sales", "orders]; DROP TABLE x; --", "=cmd|'/c calc'!A1", "varchar", 30, 0, 0, True, "x"),
]


def test_the_catalog_export_reads_sys_columns_with_comments(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)
    spy.wrapped.catalog.export_rows = _EXPORT_ROWS

    columns = source.catalog("dbo")

    assert [(c.name, c.type, c.nullable, c.comment) for c in columns] == [
        ("customer_id", "bigint", False, "Customer key"),
        ("email", "nvarchar(320)", True, None),
        ("notes", "nvarchar(max)", True, None),
        ("balance", "decimal(12,2)", False, None),
        ("seen_at", "datetime2(3)", True, None),
    ]
    sent = statements_of(spy)
    assert sent == [ms._CATALOG_IN_SCHEMA]
    assert spy.statements[0][1] == ("dbo",)


def test_a_hostile_name_in_the_catalog_is_exported_as_plain_text(
    open_source: Callable[..., tuple[Any, SpyConnection]],
) -> None:
    source, spy = open_source(_ORDERS)
    spy.wrapped.catalog.export_rows = _EXPORT_ROWS

    columns = source.catalog(None)

    hostile = columns[-1]
    assert (hostile.table, hostile.name) == ("orders]; DROP TABLE x; --", "=cmd|'/c calc'!A1")
    assert statements_of(spy) == [ms._CATALOG_ANY_SCHEMA]
