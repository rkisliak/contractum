"""``contractum test`` shows what each bound column means, from the server, the lock or a file,
asks only the configured server, and never lets a meaning change the exit code."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
import yaml
from support.auth import Outcome, run_main
from support.datasets import arrow_table, orders_rows
from support.fake_server import BASE, FakeContractum, FakeVersion, term_version_json
from support.odcs import contract_doc

TERM = "0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"
EVIL = f"https://evil.example/api/v1/glossary/terms/{TERM}/versions/1"


def _bound_bytes() -> bytes:
    document = contract_doc(version="1.1.0")
    for prop in document["schema"][0]["properties"]:
        if prop["name"] == "order_id":
            prop["authoritativeDefinitions"] = [{"type": "businessDefinition", "url": EVIL}]
    return yaml.safe_dump(document, sort_keys=False).encode("utf-8")


def _row(available: bool) -> dict[str, Any]:
    return {
        "pointer": "/schema/0/properties/0",
        "binding_pointer": "/schema/0/properties/0/authoritativeDefinitions/0/url",
        "column": "order_id",
        "term_id": TERM,
        "major": 1,
        "version": "1.4",
        "recorded": True,
        "state": "approved",
        "available": available,
        "name": "Order ID" if available else None,
        "meaning": "The order's business key." if available else None,
        "logical_type": "string",
        "classification": "internal" if available else None,
    }


def _server(*, available: bool = True, status: int = 200) -> FakeContractum:
    server = FakeContractum()
    server.add_contract(
        "payments.orders",
        [
            FakeVersion(
                "1.1.0",
                _bound_bytes(),
                status="latest",
                meanings=[_row(available)],
                meanings_status=status,
            )
        ],
        name="Orders",
    )
    return server


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch, canary_token: str) -> None:
    monkeypatch.setenv("CONTRACTUM_URL", BASE)
    monkeypatch.setenv("CONTRACTUM_TOKEN", canary_token)


def _bad(tmp_path: Path) -> Path:
    path = tmp_path / "bad.parquet"
    pq.write_table(arrow_table(orders_rows(good=False)), path)
    return path


def _run(
    argv: list[str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Outcome:
    return run_main(["test", *argv], capsys=capsys, monkeypatch=monkeypatch)


def _hosts(server: FakeContractum) -> set[str]:
    return {request.url.host for request in server.requests}


def test_a_server_run_shows_meanings_and_what_a_failing_column_should_mean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    report_path = tmp_path / "report.json"
    with _server() as server:
        outcome = _run(
            [str(_bad(tmp_path)), "--contract", "payments.orders", "--json", str(report_path)],
            capsys,
            monkeypatch,
        )
    assert outcome.code == 1
    assert _hosts(server) == {"contractum.example"}
    assert {r.method for r in server.requests} == {"GET"}
    assert "Order ID v1.4: The order's business key." in outcome.stdout
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["schema_version"] == "2"
    assert [(m["column"], m["version"], m["available"]) for m in report["meanings"]] == [
        ("order_id", "1.4", True)
    ]
    failed_on_id = [
        c for c in report["checks"] if c["status"] == "failed" and c["column"] == "order_id"
    ]
    assert failed_on_id
    assert "should mean: Order ID v1.4" in outcome.stdout


@pytest.mark.parametrize(("available", "status"), [(False, 200), (True, 403), (True, 500)])
def test_an_unreadable_meaning_shows_not_available_and_keeps_the_exit_code(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    available: bool,
    status: int,
) -> None:
    with _server() as _readable:
        expected = _run(
            [str(_bad(tmp_path)), "--contract", "payments.orders"], capsys, monkeypatch
        ).code
    with _server(available=available, status=status):
        outcome = _run([str(_bad(tmp_path)), "--contract", "payments.orders"], capsys, monkeypatch)
    assert outcome.code == expected
    assert "meaning not available" in outcome.stdout


def test_a_contract_file_asks_only_the_configured_server(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "orders.yaml"
    path.write_bytes(_bound_bytes())
    server = FakeContractum()
    server.terms[f"{TERM}/1"] = term_version_json(TERM, "1.5", "Order ID", "The business key.")
    with server:
        outcome = _run([str(_bad(tmp_path)), "--contract-file", str(path)], capsys, monkeypatch)
    assert server.targets() == [f"GET /api/v1/glossary/terms/{TERM}/versions/1"]
    assert _hosts(server) == {"contractum.example"}
    assert "Order ID v1.5: The business key." in outcome.stdout


def test_a_contract_file_without_a_server_shows_meaning_not_available(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CONTRACTUM_URL")
    path = tmp_path / "orders.yaml"
    path.write_bytes(_bound_bytes())
    outcome = _run([str(_bad(tmp_path)), "--contract-file", str(path)], capsys, monkeypatch)
    assert outcome.code == 1
    assert "order_id: meaning not available" in outcome.stdout


def test_an_offline_run_from_the_lock_shows_the_pulled_meanings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with _server():
        pulled = run_main(["pull", "payments.orders"], capsys=capsys, monkeypatch=monkeypatch)
    assert pulled.code == 0
    lock = json.loads((tmp_path / "contractum.lock").read_text(encoding="utf-8"))
    assert lock["lock_version"] == 2
    assert lock["contracts"][0]["terms"] == [{"term_id": TERM, "major": 1, "version": "1.4"}]
    with FakeContractum() as server:
        outcome = _run(
            [str(_bad(tmp_path)), "--contract", "payments.orders", "--offline"],
            capsys,
            monkeypatch,
        )
    assert server.requests == []
    assert outcome.code == 1
    assert "Order ID v1.4: The order's business key." in outcome.stdout
