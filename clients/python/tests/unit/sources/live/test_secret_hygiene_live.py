"""A source password planted in the environment leaks through no channel of a PostgreSQL run.

The canary sits only in ``CONTRACTUM_SOURCE_PASSWORD``. Each failure mode drives the real
``contractum`` entry point and the library ``connect``; then stdout and stderr (file-descriptor
level, so libpq's own C output counts too), every log record, every file under the temp tree
(config, data and cache directories and the report files) and the whole exception chain (every
cause and context, suppressed or not) must be free of it.

The network modes use the real libpq: a closed loopback port, a port that answers with no
PostgreSQL, and a small fake PostgreSQL server that asks for the password and then answers
with an error message that echoes it back (wrong password, unknown database), or refuses TLS.
"""

from __future__ import annotations

import logging
import socket
import struct
import threading
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from support.auth import Outcome, run_main
from support.drivers import require_driver

from contractum.errors import SourceError
from contractum.sources.live import connect

psycopg = require_driver("psycopg")

CANARY = "pg-canary-Sx7Qv2Lm9Tz4Rk"  # 24 characters, planted only in the environment
_SSL_REQUEST = 80877103
_GSS_REQUEST = 80877104

Scan = Callable[..., None]


# --- a fake PostgreSQL server ----------------------------------------------------------------


def _message(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack("!i", len(body) + 4) + body


def _error(code: str, text: str) -> bytes:
    fields = b"".join(
        key + value.encode() + b"\0"
        for key, value in ((b"S", "FATAL"), (b"V", "FATAL"), (b"C", code), (b"M", text))
    )
    return _message(b"E", fields + b"\0")


def _read_exact(conn: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise ConnectionError("client closed")
        data += chunk
    return data


def _startup(conn: socket.socket) -> dict[str, str] | None:
    """Answer SSL and GSS requests with 'N'; return the startup parameters (None for TLS-only)."""
    while True:
        (length,) = struct.unpack("!i", _read_exact(conn, 4))
        body = _read_exact(conn, length - 4)
        (code,) = struct.unpack("!i", body[:4])
        if code in (_SSL_REQUEST, _GSS_REQUEST):
            conn.sendall(b"N")
            continue
        items = body[4:].split(b"\0")
        return {
            items[i].decode(): items[i + 1].decode()
            for i in range(0, len(items) - 1, 2)
            if items[i]
        }


def _password(conn: socket.socket) -> str:
    conn.sendall(_message(b"R", struct.pack("!i", 3)))  # cleartext password, please
    kind = _read_exact(conn, 1)
    (length,) = struct.unpack("!i", _read_exact(conn, 4))
    payload = _read_exact(conn, length - 4)
    assert kind == b"p"
    return payload.rstrip(b"\0").decode()


def _serve(conn: socket.socket, mode: str) -> None:
    params = _startup(conn)
    if params is None:
        return
    password = _password(conn)
    if mode == "wrong-password":
        text = f'password authentication failed for user "{params["user"]}" (got {password})'
        conn.sendall(_error("28P01", text))
    elif mode == "unknown-database":
        text = f'database "{params["database"]}" does not exist (password {password})'
        conn.sendall(_error("3D000", text))


class FakePostgres:
    """A loopback server that speaks just enough of the PostgreSQL startup protocol."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.server = socket.create_server(("127.0.0.1", 0))
        self.server.settimeout(0.2)
        self.port = self.server.getsockname()[1]
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self.stopped.is_set():
            try:
                conn, _ = self.server.accept()
            except TimeoutError:
                continue
            with conn:
                conn.settimeout(5)
                if self.mode != "no-postgres":
                    try:
                        _serve(conn, self.mode)
                    except (ConnectionError, OSError):
                        pass

    def __enter__(self) -> FakePostgres:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stopped.set()
        self.thread.join(timeout=5)
        self.server.close()


def _closed_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        return int(probe.getsockname()[1])


# --- fakes for a successful run --------------------------------------------------------------


class FakeCursor:
    """Answers the adapter's catalog and sample statements for public.orders(id int4)."""

    connection = None
    adapters = psycopg.adapters

    def __init__(self) -> None:
        self.rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> None:
        text = query.as_string(self)
        if "a.attname" in text:
            self.rows = [("id", "int4", "N", "b", -1, None, -1, True)]
        elif "LIMIT" in text:
            self.rows = [(1,), (2,)]
        else:
            self.rows = [("public", "orders", 16384)]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        rows, self.rows = self.rows[:size], self.rows[size:]
        return rows

    def close(self) -> None:
        return None


class FakeConnection:
    connection = None
    adapters = psycopg.adapters
    read_only = False

    def cursor(self, name: str | None = None) -> FakeCursor:
        return FakeCursor()

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


# --- the scan --------------------------------------------------------------------------------


def _chain_text(exc: BaseException) -> str:
    """Every message, repr and traceback of ``exc`` and all exceptions linked to it."""
    texts: list[str] = []
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        texts += [str(current), repr(current), "".join(traceback.format_exception(current))]
        texts.append(str(getattr(current, "hint", "")))
        pending += [linked for linked in (current.__cause__, current.__context__) if linked]
    return "\n".join(texts)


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
                "physicalName": "public.orders",
                "logicalType": "object",
                "properties": [{"name": "id", "logicalType": "integer", "required": True}],
            }
        ],
    }
    path = tmp_path / "inputs" / "orders.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


@pytest.fixture
def run_source(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    assert_no_secret: Callable[..., None],
) -> Callable[..., Outcome]:
    """Run ``contractum test --source URL`` with every report file and scan every channel."""
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", CANARY)
    caplog.set_level(logging.DEBUG)
    reports = tmp_path / "reports"
    reports.mkdir()

    def run(url: str, *extra: str, expect: int = 2) -> Outcome:
        files = [f"--{kind}={reports / f'test.{kind}'}" for kind in ("json", "junit", "markdown")]
        argv = ["test", "--source", url, "--contract-file", str(_contract(tmp_path))]
        outcome = run_main([*argv, *files, *extra], capsys=capfd, monkeypatch=monkeypatch)
        assert outcome.code == expect, outcome.output
        assert_no_secret(outcome.stdout + outcome.stderr, CANARY)
        assert_no_secret(caplog.text, CANARY)
        for record in caplog.records:
            assert_no_secret(record.getMessage(), CANARY)
        for path in sorted(tmp_path.rglob("*")):
            if path.is_file():
                assert_no_secret(path.read_bytes().decode("utf-8", "replace"), CANARY)
        return outcome

    return run


def _library_error(url: str, assert_no_secret: Callable[..., None]) -> SourceError:
    """The error of the library path: the connection opens on the first catalog read."""
    with pytest.raises(SourceError) as raised, connect(url) as live:
        live.resolve(["public.orders"])
    assert_no_secret(_chain_text(raised.value), CANARY)
    return raised.value


# --- failure modes ---------------------------------------------------------------------------


def test_a_refused_host_leaks_nothing(
    run_source: Callable[..., Outcome], assert_no_secret: Callable[..., None]
) -> None:
    url = f"postgresql://alice@127.0.0.1:{_closed_port()}/shop"

    outcome = run_source(url)

    assert "cannot connect to PostgreSQL" in outcome.output
    assert _library_error(url, assert_no_secret).code == "connect"


def test_a_port_without_postgresql_leaks_nothing(
    run_source: Callable[..., Outcome], assert_no_secret: Callable[..., None]
) -> None:
    with FakePostgres("no-postgres") as server:
        url = f"postgresql://alice@127.0.0.1:{server.port}/shop"
        outcome = run_source(url)
        error = _library_error(url, assert_no_secret)

    assert "cannot connect to PostgreSQL" in outcome.output
    assert error.code == "connect"


def test_a_wrong_password_echoed_by_the_server_leaks_nothing(
    run_source: Callable[..., Outcome], assert_no_secret: Callable[..., None]
) -> None:
    with FakePostgres("wrong-password") as server:
        url = f"postgresql://alice@127.0.0.1:{server.port}/shop"
        outcome = run_source(url)
        error = _library_error(url, assert_no_secret)

    assert "cannot sign in to PostgreSQL" in outcome.output
    assert "(got ***)" in outcome.output
    assert error.code == "sign-in"


def test_an_unknown_database_echoing_the_password_leaks_nothing(
    run_source: Callable[..., Outcome], assert_no_secret: Callable[..., None]
) -> None:
    with FakePostgres("unknown-database") as server:
        url = f"postgresql://alice@127.0.0.1:{server.port}/nope"
        outcome = run_source(url)
        error = _library_error(url, assert_no_secret)

    assert 'database "nope" does not exist' in outcome.output
    assert "***" in str(error)


def test_a_server_refusing_tls_leaks_nothing(
    run_source: Callable[..., Outcome], assert_no_secret: Callable[..., None]
) -> None:
    with FakePostgres("tls-refused") as server:
        url = f"postgresql://alice@127.0.0.1:{server.port}/shop?sslmode=require"
        outcome = run_source(url)
        error = _library_error(url, assert_no_secret)

    assert "cannot connect to PostgreSQL" in outcome.output
    assert error.code == "connect"


def test_a_driver_error_echoing_the_password_in_message_cause_and_context_leaks_nothing(
    run_source: Callable[..., Outcome],
    monkeypatch: pytest.MonkeyPatch,
    assert_no_secret: Callable[..., None],
) -> None:
    def echo(**kwargs: Any) -> Any:
        logging.getLogger("psycopg").critical("connecting with %s", kwargs["password"])
        try:
            try:
                raise ValueError(f"context holds {kwargs['password']}")
            except ValueError as context:
                raise KeyError(f"cause holds {kwargs['password']}") from context
        except KeyError as cause:
            error = psycopg.OperationalError(
                f'invalid URI "postgresql://alice:{kwargs["password"]}@db/shop"'
            )
            raise error from cause

    monkeypatch.setattr(psycopg, "connect", echo)
    url = "postgresql://alice@db.example:5432/shop"

    outcome = run_source(url)
    error = _library_error(url, assert_no_secret)

    assert "postgresql://alice:***@db/shop" in outcome.output
    assert "cause holds ***" in str(error)
    assert error.__cause__ is None
    assert error.__context__ is None


def test_an_internal_error_with_debug_prints_a_redacted_traceback(
    run_source: Callable[..., Outcome], monkeypatch: pytest.MonkeyPatch
) -> None:
    from contractum.sources.live.postgres import PostgresSource

    def broken(self: Any, candidates: Any, timeout: Any = None) -> Any:
        raise RuntimeError(f"internal failure near {CANARY}")

    monkeypatch.setenv("CONTRACTUM_DEBUG", "1")
    monkeypatch.setattr(psycopg, "connect", lambda **kwargs: FakeConnection())
    monkeypatch.setattr(PostgresSource, "resolve", broken)

    outcome = run_source("postgresql://alice@db.example:5432/shop")

    assert "internal error: RuntimeError" in outcome.stderr
    assert "Traceback" in outcome.stderr
    assert "internal failure near ***" in outcome.stderr


def test_a_successful_run_holds_the_password_nowhere(
    run_source: Callable[..., Outcome],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    assert_no_secret: Callable[..., None],
) -> None:
    seen: list[dict[str, Any]] = []

    def accept(**kwargs: Any) -> FakeConnection:
        seen.append(kwargs)
        return FakeConnection()

    monkeypatch.setattr(psycopg, "connect", accept)
    url = "postgresql://alice@db.example:5432/shop"

    outcome = run_source(url, expect=0)
    with connect(url) as live:
        ref = live.resolve(["public.orders"])
        descriptor = repr(live.descriptor)

    assert seen[0]["password"] == CANARY
    assert ref.display == "public.orders"
    assert_no_secret(descriptor, CANARY)
    report = (tmp_path / "reports" / "test.json").read_text(encoding="utf-8")
    assert '"location": "postgres://db.example:5432/shop/public.orders"' in report
    assert '"auth": "password"' in report
    assert "rows" in outcome.output
