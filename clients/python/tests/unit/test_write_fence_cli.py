"""Every CLI command and every public Client method is read-only towards the Contractum API.

One recording fake server serves the whole session. The proof has two halves: each server-backed
command leaves at least one recorded request (a command that never reached the server proves
nothing), and every recorded request is a GET or a HEAD. Not a single POST is sent.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml
from support.datasets import arrow_table, orders_rows
from support.flows import Credentials, client_methods, config_flow, read_flow, sign_in_flow
from support.odcs import contract_doc
from support.runs import BASE
from support.session import ME, Session, recording_server

from contractum import Client
from contractum.sources import live
from contractum.sources.live import (
    LiveSource,
    ProbeResult,
    ProbeStage,
    ReadResult,
    SampleLimits,
    SourceDescriptor,
    TableRef,
)
from contractum.sources.live.catalog import CatalogColumn

_READS = frozenset({"GET", "HEAD"})


def violations(requests: list[httpx.Request]) -> list[str]:
    """The recorded requests the read-only fence forbids: everything but GET and HEAD."""
    return [
        f"{request.method} {request.url.path}"
        for request in requests
        if request.method not in _READS
    ]


@pytest.fixture
def server() -> Any:
    return recording_server()


@pytest.fixture
def session(
    server: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Session:
    return Session(server, capsys, monkeypatch)


class _OrdersSource:
    """A live source holding the conforming orders rows; no database behind it."""

    descriptor = SourceDescriptor("postgres", "db.example", 5432, "shop", None, "none", "test")

    def __init__(self) -> None:
        self.table = arrow_table(orders_rows(good=True))

    def probe(self, table: str | None = None, timeout: int | None = None) -> ProbeResult:
        stages = ("connect", "sign-in", "structure")
        return ProbeResult(tuple(ProbeStage(name, True, "") for name in stages), ("orders",))

    def resolve(self, candidates: Sequence[str], timeout: int | None = None) -> TableRef:
        return TableRef(("public", "orders"), "public.orders")

    def schema(self, ref: TableRef, timeout: int | None = None) -> pa.Schema:
        return self.table.schema

    def read(self, ref: TableRef, columns: Sequence[str], limits: SampleLimits) -> ReadResult:
        rows = self.table.select(list(columns)).slice(0, limits.rows)
        return ReadResult(rows, rows.num_rows, False, None)

    def catalog(
        self, schema: str | None, timeout: int | None = None, max_columns: int = 5000
    ) -> list[CatalogColumn]:
        return [
            CatalogColumn("public", "orders", field.name, str(field.type), field.nullable, None)
            for field in self.table.schema
        ]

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


def _parquet(tmp_path: Path) -> Path:
    path = tmp_path / "orders.parquet"
    pq.write_table(arrow_table(orders_rows(good=True)), path)
    return path


def test_every_command_and_client_method_stays_read_only(
    session: Session,
    server: Any,
    tmp_path: Path,
    canary_token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    creds = Credentials(canary_token)
    monkeypatch.chdir(tmp_path)
    with server:
        sign_in_flow(session, creds)
        read_flow(session, tmp_path, _parquet(tmp_path), creds)
        config_flow(session)
        before = len(server.requests)
        with Client(BASE, token=creds.pat, cache=False) as client:
            client_methods(client)
        client_requests = len(server.requests) - before

    silent = sorted(name for name, count in session.reached.items() if count < 1)
    assert silent == [], f"commands that never reached the server: {silent}"
    assert len(session.reached) >= 16
    assert len(session.local) >= 8
    assert client_requests >= 15
    assert violations(server.requests) == []
    assert [r.url.path for r in server.requests if r.method == "POST"] == []


def test_the_live_source_commands_stay_read_only(
    session: Session,
    server: Any,
    tmp_path: Path,
    canary_token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def connect(source: str) -> LiveSource:
        return _OrdersSource()

    monkeypatch.setattr(live, "connect", connect)
    monkeypatch.chdir(tmp_path)
    url = "postgresql://reader@db.example:5432/shop"
    document = tmp_path / "orders.yaml"
    document.write_text(yaml.safe_dump(contract_doc()), encoding="utf-8")
    with server:
        session.run("login", "--token", "-", stdin=canary_token)
        before = len(server.requests)
        session.run("source", "test", url, backed=False)
        catalog = tmp_path / "catalog.json"
        session.run("catalog", "export", url, "-o", str(catalog), backed=False)
        session.run("test", "--source", url, "--contract-file", str(document), backed=False)
        local_requests = len(server.requests) - before
        session.run("test", "--source", url, "--contract", "payments.orders", label="live test")

    assert local_requests == 0
    assert json.loads(catalog.read_text(encoding="utf-8"))["format"] == "contractum-catalog"
    assert session.reached["live test"] >= 1
    assert violations(server.requests) == []
    assert {request.method for request in server.requests} == {"GET"}


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "POST"])
def test_the_checker_flags_every_write_it_is_given(method: str) -> None:
    planted = [httpx.Request(method, f"{BASE}/api/v1/contracts/contracts")]
    assert violations(planted) == [f"{method} /api/v1/contracts/contracts"]


def test_the_checker_accepts_reads_only() -> None:
    allowed = [httpx.Request("GET", f"{BASE}{ME}"), httpx.Request("HEAD", f"{BASE}{ME}")]
    assert violations(allowed) == []


@pytest.mark.parametrize("path", ["login", "refresh", "logout"])
def test_the_checker_flags_a_post_to_the_former_auth_endpoints(path: str) -> None:
    planted = [httpx.Request("POST", f"{BASE}/api/v1/identity/auth/{path}")]
    assert violations(planted) == [f"POST /api/v1/identity/auth/{path}"]
