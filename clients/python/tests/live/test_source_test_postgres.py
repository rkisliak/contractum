"""``contractum source test`` against a real PostgreSQL 18: each step, its exit code, no row read.

The ``postgres`` container fixture is in ``tests/live/conftest.py``. Every connection the command
opens is wrapped in ``support.live_spy`` so the tests can show the check sends catalog statements
only.
"""

from __future__ import annotations

import socket
from collections.abc import Callable
from typing import Any

import pytest
from support.auth import Outcome, run_main
from support.drivers import require_driver
from support.live_spy import SpyConnection, statements_of

psycopg = require_driver("psycopg")


@pytest.fixture
def spies(monkeypatch: pytest.MonkeyPatch) -> list[SpyConnection]:
    """Every connection the command opens, wrapped so its statements are recorded."""
    opened: list[SpyConnection] = []
    real = psycopg.connect

    def connect(*args: Any, **kwargs: Any) -> SpyConnection:
        opened.append(SpyConnection(real(*args, **kwargs)))
        return opened[-1]

    monkeypatch.setattr(psycopg, "connect", connect)
    return opened


@pytest.fixture
def run_check(
    postgres: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Outcome]:
    """Run ``contractum source test <the container>`` with ``password`` in the environment."""
    monkeypatch.delenv("PGSERVICE", raising=False)

    def run(*argv: str, password: str | None = None, port: int | None = None) -> Outcome:
        monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", password or postgres["password"])
        url = f"postgresql://postgres@{postgres['host']}:{port or postgres['port']}/postgres"
        return run_main(["source", "test", url, *argv], capsys=capsys, monkeypatch=monkeypatch)

    return run


def _catalog_only(spies: list[SpyConnection]) -> None:
    """No statement reads table rows: no LIMIT, and every statement reads pg_catalog."""
    for spy in spies:
        assert all(" LIMIT " not in text for text in statements_of(spy))
        assert all("pg_catalog." in text for text in statements_of(spy))


def test_the_right_password_passes_every_step_and_lists_the_tables(
    run_check: Callable[..., Outcome], spies: list[SpyConnection]
) -> None:
    outcome = run_check()

    assert outcome.code == 0, outcome.output
    lines = outcome.stdout.splitlines()
    assert lines[0].startswith("connect: ok (")
    assert lines[1] == "sign-in: ok (postgres)"
    assert lines[2].startswith("structure: ok (")
    assert "tables or views in schema public" in lines[2]
    assert {"  orders", "  orders_bad"} <= set(lines[3:])
    assert "checking postgres: host" in outcome.stderr
    assert len(spies) == 1
    _catalog_only(spies)


def test_a_table_check_reads_its_columns_and_no_row(
    run_check: Callable[..., Outcome], spies: list[SpyConnection]
) -> None:
    outcome = run_check("--table", "public.orders", "--timeout", "30")

    assert outcome.code == 0, outcome.output
    assert outcome.stdout.splitlines()[2] == "structure: ok (table public.orders, 4 columns)"
    _catalog_only(spies)


def test_a_wrong_password_fails_the_sign_in_and_exits_2_without_echoing_it(
    run_check: Callable[..., Outcome],
    spies: list[SpyConnection],
    assert_no_secret: Callable[..., None],
) -> None:
    wrong = "W" * 20

    outcome = run_check(password=wrong)

    assert outcome.code == 2
    lines = outcome.stdout.splitlines()
    assert lines[0].startswith("connect: ok (")
    assert lines[1].startswith("sign-in: failed (cannot sign in to PostgreSQL")
    assert lines[2] == "structure: not run"
    assert "error: the sign-in step of the connection check failed" in outcome.stderr
    assert "hint: check the user name; set CONTRACTUM_SOURCE_PASSWORD" in outcome.stderr
    assert_no_secret(outcome.output, wrong)
    assert spies == []


def test_a_missing_table_fails_the_structure_step_and_exits_2(
    run_check: Callable[..., Outcome], spies: list[SpyConnection]
) -> None:
    outcome = run_check("--table", "public.nope")

    assert outcome.code == 2
    assert outcome.stdout.splitlines()[2].startswith(
        "structure: failed (no table or view named 'public.nope'"
    )
    assert "error: the structure step of the connection check failed" in outcome.stderr
    _catalog_only(spies)


def test_an_unreachable_port_fails_the_connect_step_and_exits_2(
    run_check: Callable[..., Outcome], spies: list[SpyConnection]
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as closed:
        port = closed.getsockname()[1]

    outcome = run_check(port=port)

    assert outcome.code == 2
    lines = outcome.stdout.splitlines()
    assert lines[0].startswith("connect: failed (cannot connect to PostgreSQL")
    assert lines[1:] == ["sign-in: not run", "structure: not run"]
    assert "error: the connect step of the connection check failed" in outcome.stderr
    assert spies == []
