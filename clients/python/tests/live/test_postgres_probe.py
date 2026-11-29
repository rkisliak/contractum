"""The staged connection check and the ignored libpq files against a real PostgreSQL 18.

The ``postgres`` container fixture is in ``tests/live/conftest.py``. Each source here records its
statements through ``support.live_spy`` so the tests can show that a check reads no table row.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from support.drivers import require_driver
from support.live_spy import SpyConnection, statements_of

from contractum.sources.live.spec import parse_source

psycopg = require_driver("psycopg")

from contractum.sources.live.postgres import PostgresSource  # noqa: E402  (postgres extra)


@pytest.fixture
def open_source(
    postgres: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[PostgresSource, list[SpyConnection]]]:
    """A source on the container (not yet connected) and the spies of its connections."""
    monkeypatch.delenv("PGSERVICE", raising=False)
    url = f"postgresql://postgres@{postgres['host']}:{postgres['port']}/postgres"

    def open_(password: str | None) -> tuple[PostgresSource, list[SpyConnection]]:
        if password is None:
            monkeypatch.delenv("CONTRACTUM_SOURCE_PASSWORD", raising=False)
        else:
            monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", password)
        spies: list[SpyConnection] = []

        def connect(**kwargs: Any) -> SpyConnection:
            spies.append(SpyConnection(psycopg.connect(**kwargs)))
            return spies[-1]

        return PostgresSource(parse_source(url), connect=connect), spies

    return open_


def _stages(result: Any) -> list[tuple[str, bool]]:
    return [(stage.name, stage.ok) for stage in result.stages]


def _no_sample(spies: list[SpyConnection]) -> None:
    for spy in spies:
        assert all(" LIMIT " not in text for text in statements_of(spy))
        assert all("pg_catalog." in text for text in statements_of(spy))


def test_the_right_password_passes_three_stages_and_lists_the_tables(
    postgres: dict[str, Any], open_source: Callable[..., Any]
) -> None:
    source, spies = open_source(postgres["password"])

    with source:
        result = source.probe()

    assert _stages(result) == [("connect", True), ("sign-in", True), ("structure", True)]
    assert result.stages[1].detail == "postgres"
    assert {"orders", "orders_bad"} <= set(result.tables)
    assert "tables or views in schema public" in result.stages[2].detail
    _no_sample(spies)


def test_a_table_check_reads_its_columns_and_no_row(
    postgres: dict[str, Any], open_source: Callable[..., Any]
) -> None:
    source, spies = open_source(postgres["password"])

    with source:
        result = source.probe("public.orders")

    assert result.ok
    assert result.stages[2].detail == "table public.orders, 4 columns"
    _no_sample(spies)


def test_a_wrong_password_fails_the_sign_in_and_skips_the_structure(
    open_source: Callable[..., Any], assert_no_secret: Callable[..., None]
) -> None:
    wrong = "W" * 20
    source, spies = open_source(wrong)

    with source:
        result = source.probe()

    assert _stages(result) == [("connect", True), ("sign-in", False)]
    assert "cannot sign in to PostgreSQL" in result.stages[1].detail
    assert_no_secret(repr(result), wrong)
    assert spies == []


def test_a_missing_table_fails_the_structure_stage(
    postgres: dict[str, Any], open_source: Callable[..., Any]
) -> None:
    source, spies = open_source(postgres["password"])

    with source:
        result = source.probe("public.nope")

    assert _stages(result) == [("connect", True), ("sign-in", True), ("structure", False)]
    assert "no table or view named 'public.nope'" in result.stages[2].detail
    _no_sample(spies)


def test_a_closed_port_fails_the_connect_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    monkeypatch.delenv("PGSERVICE", raising=False)

    with PostgresSource(parse_source(f"postgresql://postgres@127.0.0.1:{port}/postgres")) as source:
        result = source.probe()

    assert _stages(result) == [("connect", False)]
    assert "cannot connect to PostgreSQL" in result.stages[0].detail


def test_planted_pgpass_service_file_and_pgoptions_are_ignored(
    postgres: dict[str, Any],
    open_source: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    pgpass = home / ".pgpass"
    pgpass.write_text(f"*:*:*:*:{postgres['password']}\n", encoding="utf-8")
    pgpass.chmod(0o600)
    service = home / "pg_service.conf"
    service.write_text(
        f"[x]\nhost=127.0.0.2\nport=1\npassword={postgres['password']}\n", encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PGPASSFILE", str(pgpass))
    monkeypatch.setenv("PGSERVICEFILE", str(service))
    monkeypatch.setenv("PGOPTIONS", "-c default_transaction_read_only=off -c search_path=public")
    monkeypatch.setenv("PGHOST", "127.0.0.2")
    monkeypatch.setenv("PGPORT", "1")

    # The real password sits only in the planted files: the sign-in must fail.
    without, _ = open_source(None)
    with without:
        refused = without.probe()
    # With the password from the environment the planted host, port and options change nothing.
    source, spies = open_source(postgres["password"])
    with source:
        accepted = source.probe("public.orders")
        session = spies[0].wrapped
        read_only = session.execute("SHOW default_transaction_read_only").fetchone()[0]
        search_path = session.execute("SHOW search_path").fetchone()[0]

    assert _stages(refused) == [("connect", True), ("sign-in", False)]
    assert accepted.ok
    assert (read_only, search_path) == ("on", "pg_catalog")
