"""``contractum test --source`` against a real PostgreSQL 18 table, schema-only and sampled.

The module starts its own ``postgres:18`` container through testcontainers and removes it at the
end; it touches no other container. Without Docker the tests skip, unless
``CONTRACTUM_REQUIRE_DOCKER=1`` asks for a failure instead.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from support.auth import Outcome, run_main

pytestmark = pytest.mark.live

psycopg = pytest.importorskip("psycopg")

_ROWS = [
    (1, "10.50", "new"),
    (2, "20.00", "paid"),
    (3, "0.99", "paid"),
]
_SETUP = [
    "CREATE TABLE public.orders (id integer NOT NULL, amount numeric(12,2) NOT NULL, "
    "status varchar(20) NOT NULL, created_at timestamptz)",
    "CREATE TABLE public.orders_bad (LIKE public.orders)",
]
_CONNECT_DEADLINE = 90.0


def _docker_answers() -> bool:
    try:
        import docker

        docker.from_env().ping()
    except Exception:
        return False
    return True


@pytest.fixture(scope="module")
def postgres() -> Iterator[dict[str, Any]]:
    """A fresh postgres:18 with public.orders (conforming) and public.orders_bad (one bad row)."""
    if not _docker_answers():
        if os.environ.get("CONTRACTUM_REQUIRE_DOCKER") == "1":
            pytest.fail("Docker is not available and CONTRACTUM_REQUIRE_DOCKER=1")
        pytest.skip("Docker is not available")
    from testcontainers.core.container import DockerContainer

    password = secrets.token_hex(8)
    container = (
        DockerContainer("postgres:18")
        .with_env("POSTGRES_PASSWORD", password)
        .with_exposed_ports(5432)
    )
    with container:
        host = container.get_container_host_ip()
        port = int(container.get_exposed_port(5432))
        with _wait_for(host, port, password) as conn:
            for statement in _SETUP:
                conn.execute(statement)
            for table, rows in (
                ("orders", _ROWS),
                ("orders_bad", [*_ROWS, (4, "-5.00", "new")]),
            ):
                for row in rows:
                    conn.execute(
                        psycopg.sql.SQL("INSERT INTO public.{} VALUES (%s, %s, %s, now())").format(
                            psycopg.sql.Identifier(table)
                        ),
                        row,
                    )
            conn.commit()
        yield {"host": host, "port": port, "password": password}


def _wait_for(host: str, port: int, password: str) -> Any:
    deadline = time.monotonic() + _CONNECT_DEADLINE
    while True:
        try:
            conn = psycopg.connect(
                host=host, port=port, dbname="postgres", user="postgres", password=password
            )
            conn.execute("SELECT 1")
            return conn
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def _contract(
    tmp_path: Path, *, name: str = "orders", physical_name: str | None = "orders"
) -> Path:
    obj: dict[str, Any] = {
        "name": name,
        "logicalType": "object",
        "properties": [
            {"name": "id", "logicalType": "integer", "required": True},
            {
                "name": "amount",
                "logicalType": "number",
                "required": True,
                "logicalTypeOptions": {"minimum": 0},
            },
            {
                "name": "status",
                "logicalType": "string",
                "required": True,
                "enum": [{"value": "new"}, {"value": "paid"}],
            },
            {"name": "created_at", "logicalType": "timestamp"},
        ],
    }
    if physical_name is not None:
        obj["physicalName"] = physical_name
    document = {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": "payments.orders",
        "name": "Orders",
        "version": "1.0.0",
        "status": "active",
        "schema": [obj],
    }
    path = tmp_path / f"{name}-{physical_name}.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


@pytest.fixture
def run_live(
    postgres: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Outcome]:
    """Run ``contractum test --source <the container>`` with the password in the environment."""

    def run(*argv: str, password: str | None = None) -> Outcome:
        monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", password or postgres["password"])
        url = f"postgresql://postgres@{postgres['host']}:{postgres['port']}/postgres"
        return run_main(["test", "--source", url, *argv], capsys=capsys, monkeypatch=monkeypatch)

    return run


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Every statement the live source sends: (template id, text), recorded at the gate."""
    from contractum.sources.live import gate

    sent: list[tuple[str, str]] = []
    real = gate.execute_readonly

    def spy(cursor: Any, statement: gate.Statement, composed: Any = None) -> None:
        sent.append((statement.template_id, statement.text))
        real(cursor, statement, composed)

    monkeypatch.setattr(gate, "execute_readonly", spy)
    return sent


def test_schema_only_reads_the_catalog_and_no_table_row(
    run_live: Callable[..., Outcome], statements: list[tuple[str, str]], tmp_path: Path
) -> None:
    outcome = run_live(
        "--table", "public.orders", "--schema-only", "--contract-file", str(_contract(tmp_path))
    )

    assert outcome.code == 0, outcome.output
    assert "orders" in outcome.stdout
    assert {template for template, _ in statements} <= {"pg.resolve", "pg.names", "pg.columns"}
    assert all('"orders"' not in text for _, text in statements)


def test_schema_only_reports_a_type_mismatch(
    run_live: Callable[..., Outcome], tmp_path: Path
) -> None:
    contract = _contract(tmp_path)
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    document["schema"][0]["properties"][2]["logicalType"] = "integer"
    contract.write_text(yaml.safe_dump(document), encoding="utf-8")

    outcome = run_live("--schema-only", "--contract-file", str(contract))

    assert outcome.code == 1, outcome.output


def test_sample_of_conforming_rows_exits_0_with_an_explicit_column_list(
    run_live: Callable[..., Outcome], statements: list[tuple[str, str]], tmp_path: Path
) -> None:
    outcome = run_live("--contract-file", str(_contract(tmp_path)), "--json", "-")

    assert outcome.code == 0, outcome.output
    report = json.loads(outcome.stdout)
    assert report["dataset"]["kind"] == "postgres"
    assert report["dataset"]["location"].endswith("/postgres/public.orders")
    assert report["dataset"]["rows_tested"] == 3
    assert report["dataset"]["rows_total"] == 3
    samples = [text for template, text in statements if template == "pg.sample"]
    assert samples == [
        'SELECT "id", "amount", "status", "created_at" FROM "public"."orders" LIMIT 10001'
    ]


def test_sample_with_a_planted_violation_exits_1(
    run_live: Callable[..., Outcome], tmp_path: Path
) -> None:
    outcome = run_live("--table", "public.orders_bad", "--contract-file", str(_contract(tmp_path)))

    assert outcome.code == 1, outcome.output


def test_limit_reads_a_first_n_window(run_live: Callable[..., Outcome], tmp_path: Path) -> None:
    outcome = run_live("--limit", "2", "--contract-file", str(_contract(tmp_path)), "--json", "-")

    assert outcome.code == 0, outcome.output
    dataset = json.loads(outcome.stdout)["dataset"]
    assert dataset["rows_tested"] == 2
    assert dataset["rows_total"] is None


@pytest.mark.parametrize(
    ("name", "physical_name", "table", "code"),
    [
        ("orders", "orders_bad", None, 1),
        ("orders_bad", None, None, 1),
        ("orders", "orders_bad", "orders", 0),
        ("orders", "missing", "ORDERS", 0),
    ],
    ids=["physical-name", "name", "table-wins", "case-insensitive-table"],
)
def test_the_table_comes_from_table_then_physical_name_then_name(
    run_live: Callable[..., Outcome],
    tmp_path: Path,
    name: str,
    physical_name: str | None,
    table: str | None,
    code: int,
) -> None:
    contract = _contract(tmp_path, name=name, physical_name=physical_name)
    argv = ["--contract-file", str(contract)] + (["--table", table] if table else [])

    outcome = run_live(*argv)

    assert outcome.code == code, outcome.output


def test_an_unknown_table_is_a_usage_error(
    run_live: Callable[..., Outcome], tmp_path: Path
) -> None:
    outcome = run_live("--table", "public.nope", "--contract-file", str(_contract(tmp_path)))

    assert outcome.code == 2
    assert "no table or view named 'public.nope'" in outcome.output


def test_a_wrong_password_exits_2_without_echoing_it(
    run_live: Callable[..., Outcome],
    tmp_path: Path,
    assert_no_secret: Callable[..., None],
) -> None:
    wrong = "W" * 20
    outcome = run_live("--contract-file", str(_contract(tmp_path)), password=wrong)

    assert outcome.code == 2
    assert "cannot connect to PostgreSQL" in outcome.output
    assert_no_secret(outcome.output, wrong)


def test_a_password_in_the_url_is_refused_before_connecting(
    postgres: dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    assert_no_secret: Callable[..., None],
) -> None:
    def no_connect(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("connected although the URL carried a password")

    monkeypatch.setattr(psycopg, "connect", no_connect)
    url = f"postgresql://postgres:{postgres['password']}@{postgres['host']}:{postgres['port']}/postgres"

    outcome = run_main(
        ["test", "--source", url, "--contract-file", str(_contract(tmp_path))],
        capsys=capsys,
        monkeypatch=monkeypatch,
    )

    assert outcome.code == 2
    assert "CONTRACTUM_SOURCE_PASSWORD" in outcome.output
    assert_no_secret(outcome.output, postgres["password"])
