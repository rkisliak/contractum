"""The bounds of a live read against a real PostgreSQL 18: rows, deadline, ranges, no data on disk.

The ``postgres`` container fixture is in ``tests/live/conftest.py``; this module adds its own
tables to it: ``public.t25`` (25 rows), ``public.slow`` (a view that sleeps a little per row)
and ``public.people`` (e-mail addresses carrying a random marker, one of them invalid).
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from support.auth import Outcome, run_main
from support.drivers import require_driver

psycopg = require_driver("psycopg")

MARKER = f"mk{secrets.token_hex(6)}"
_SETUP = [
    "CREATE TABLE public.t25 (id integer NOT NULL)",
    "INSERT INTO public.t25 SELECT g FROM generate_series(1, 25) AS g",
    "CREATE FUNCTION public.slow_id(i integer) RETURNS integer LANGUAGE sql VOLATILE AS "
    "$$ SELECT pg_sleep(0.005); SELECT i $$",
    "CREATE VIEW public.slow AS SELECT public.slow_id(g) AS id "
    "FROM generate_series(1, 1000000) AS g",
    "CREATE TABLE public.people (id integer NOT NULL, email text NOT NULL)",
]


@pytest.fixture(scope="module")
def tables(postgres: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The container with the tables of this module."""
    with psycopg.connect(
        host=postgres["host"],
        port=postgres["port"],
        dbname="postgres",
        user="postgres",
        password=postgres["password"],
        autocommit=True,
    ) as conn:
        for statement in _SETUP:
            conn.execute(statement)
        for number in range(1, 6):
            conn.execute(
                "INSERT INTO public.people VALUES (%s, %s)",
                (number, f"{MARKER}-{number}@example.com"),
            )
        conn.execute("INSERT INTO public.people VALUES (6, %s)", (f"{MARKER}-not-an-address",))
    yield postgres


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
                "physicalName": table,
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


@pytest.fixture
def run_live(
    tables: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Outcome]:
    """Run ``contractum test --source <the container> ARGS``."""

    def run(*argv: str) -> Outcome:
        monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", tables["password"])
        url = f"postgresql://postgres@{tables['host']}:{tables['port']}/postgres"
        return run_main(["test", "--source", url, *argv], capsys=capsys, monkeypatch=monkeypatch)

    return run


@pytest.mark.parametrize(
    ("limit", "rows", "partial", "stop"),
    [("25", 25, False, None), ("24", 24, True, "rows"), ("26", 25, False, None)],
    ids=["exactly-n", "n-minus-one", "n-plus-one"],
)
def test_a_table_of_n_rows_is_a_full_read_at_limit_n_and_partial_below(
    run_live: Callable[..., Outcome],
    tmp_path: Path,
    limit: str,
    rows: int,
    partial: bool,
    stop: str | None,
) -> None:
    contract = _contract(tmp_path, "t25", _ID)

    outcome = run_live("--contract-file", str(contract), "--limit", limit, "--json", "-")

    assert outcome.code == 0, outcome.output
    dataset = json.loads(outcome.stdout)["dataset"]
    assert dataset["rows_tested"] == rows
    assert dataset["partial"] is partial
    assert dataset.get("stop_reason") == stop
    assert dataset["requested_limit"] == int(limit)


def test_the_deadline_cuts_a_slow_read_and_reports_the_rows_read(
    run_live: Callable[..., Outcome], tmp_path: Path
) -> None:
    contract = _contract(tmp_path, "slow", _ID)

    started = time.monotonic()
    outcome = run_live("--contract-file", str(contract), "--timeout", "2", "--json", "-")
    elapsed = time.monotonic() - started

    assert outcome.code == 0, outcome.output
    assert elapsed < 10
    dataset = json.loads(outcome.stdout)["dataset"]
    assert dataset["stop_reason"] == "timeout"
    assert dataset["partial"] is True
    assert 0 < dataset["rows_tested"] < 10_000
    assert "warning: the read stopped at the time limit after" in outcome.stderr


def test_the_connection_is_usable_after_a_deadline(
    tables: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from contractum.sources.live import SampleLimits, connect

    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", tables["password"])
    url = f"postgresql://postgres@{tables['host']}:{tables['port']}/postgres"
    with connect(url) as live:
        # 2 s, like the CLI case above: the first batch of 100 rows alone takes 0.5 s of sleep,
        # so a 1 s deadline left too little margin on a busy machine (the read then got no row).
        cut = live.read(live.resolve(["public.slow"]), ["id"], SampleLimits(10_000, 2))
        whole = live.read(live.resolve(["public.t25"]), ["id"], SampleLimits(100, 60))

    assert cut.stop_reason == "timeout"
    assert cut.rows_read > 0
    assert (whole.rows_read, whole.partial) == (25, False)


@pytest.mark.parametrize(
    "argv",
    [
        ["--limit", "1000001"],
        ["--limit", "0"],
        ["--timeout", "601"],
        ["--timeout", "0"],
    ],
    ids=["limit-above-ceiling", "limit-zero", "timeout-above-ceiling", "timeout-zero"],
)
def test_a_bound_out_of_range_exits_2_before_connecting(
    run_live: Callable[..., Outcome],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
) -> None:
    def refuse(**kwargs: Any) -> Any:
        raise AssertionError("connected although a bound was out of range")

    monkeypatch.setattr(psycopg, "connect", refuse)

    outcome = run_live("--contract-file", str(_contract(tmp_path, "t25", _ID)), *argv)

    assert outcome.code == 2, outcome.output
    assert "AssertionError" not in outcome.output


def test_no_row_value_reaches_any_file_only_masked_failure_samples(
    run_live: Callable[..., Outcome], tmp_path: Path
) -> None:
    properties = [
        *_ID,
        {
            "name": "email",
            "logicalType": "string",
            "required": True,
            "classification": "pii",
            "logicalTypeOptions": {"pattern": "^[^@]+@example[.]com$"},
        },
    ]
    contract = _contract(tmp_path, "people", properties)
    reports = tmp_path / "reports"
    reports.mkdir()

    outcome = run_live(
        "--contract-file",
        str(contract),
        f"--json={reports / 'r.json'}",
        f"--junit={reports / 'r.xml'}",
        f"--markdown={reports / 'r.md'}",
    )

    assert outcome.code == 1, outcome.output
    assert MARKER not in outcome.output
    report = json.loads((reports / "r.json").read_text(encoding="utf-8"))
    failed = [check for check in report["checks"] if check["status"] == "failed"]
    assert failed, "the invalid address must fail a check"
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert len(files) >= 4
    for path in files:
        assert MARKER not in path.read_bytes().decode("utf-8", "replace"), path
