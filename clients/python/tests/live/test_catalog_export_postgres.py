"""``contractum catalog export`` against a real PostgreSQL 18: types, nullability, comments, no row.

The ``postgres`` container fixture is in ``tests/live/conftest.py``; this module adds one schema of
its own. Every connection the command opens is wrapped in ``support.live_spy``, so the test shows
the export sends the ``pg.catalog`` statement only (no ``pg.sample``, no ``LIMIT``). The exported
file, with its time replaced, equals the golden file
``tests/fixtures/catalog/contractum-catalog-v1.json`` that the server's upload parser is tested
against.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from support.auth import Outcome, run_main
from support.drivers import require_driver
from support.live_spy import SpyConnection, statements_of

psycopg = require_driver("psycopg")

GOLDEN = Path(__file__).parent.parent / "fixtures" / "catalog" / "contractum-catalog-v1.json"
_SETUP = (
    "CREATE SCHEMA glossary_export",
    "CREATE TABLE glossary_export.customers ("
    " customer_id bigint NOT NULL,"
    " email varchar(320),"
    " balance numeric(12,2) NOT NULL,"
    " tags text[],"
    " created_at timestamptz)",
    "COMMENT ON COLUMN glossary_export.customers.customer_id IS 'Customer key'",
    "COMMENT ON COLUMN glossary_export.customers.email IS 'Primary contact email'",
    'CREATE TABLE glossary_export."Order Lines" (line_no integer NOT NULL, sku char(12))',
    "COMMENT ON COLUMN glossary_export.\"Order Lines\".sku IS 'Stock keeping unit'",
    "INSERT INTO glossary_export.customers VALUES (1, 'secret-row@example.com', 9.99, NULL, now())",
)


@pytest.fixture(scope="module")
def schema(postgres: dict[str, Any]) -> str:
    """The ``glossary_export`` schema, created once in the module's container."""
    with psycopg.connect(
        host=postgres["host"],
        port=postgres["port"],
        user="postgres",
        password=postgres["password"],
        dbname="postgres",
        autocommit=True,
    ) as conn:
        for statement in _SETUP:
            conn.execute(statement)
    return "glossary_export"


@pytest.fixture
def spies(monkeypatch: pytest.MonkeyPatch) -> list[SpyConnection]:
    opened: list[SpyConnection] = []
    real = psycopg.connect

    def connect(*args: Any, **kwargs: Any) -> SpyConnection:
        opened.append(SpyConnection(real(*args, **kwargs)))
        return opened[-1]

    monkeypatch.setattr(psycopg, "connect", connect)
    return opened


@pytest.fixture
def run_export(
    postgres: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Outcome]:
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", postgres["password"])
    url = f"postgresql://postgres@{postgres['host']}:{postgres['port']}/postgres"

    def run(*argv: str) -> Outcome:
        return run_main(["catalog", "export", url, *argv], capsys=capsys, monkeypatch=monkeypatch)

    return run


def test_one_schema_exports_types_nullability_and_comments_and_no_row(
    schema: str, run_export: Callable[..., Outcome], spies: list[SpyConnection], tmp_path: Path
) -> None:
    path = tmp_path / "catalog.json"
    outcome = run_export("--schema", schema, "-o", str(path))

    assert outcome.code == 0, outcome.output
    text = path.read_text(encoding="utf-8")
    document = json.loads(text)
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert document == {**golden, "generated_at": document["generated_at"]}
    tables = {table["name"]: table["columns"] for table in document["tables"]}
    customers = tables["customers"]
    assert customers[0] == {
        "name": "customer_id",
        "type": "bigint",
        "nullable": False,
        "comment": "Customer key",
    }
    assert "secret-row@example.com" not in text
    assert len(spies) == 1
    sent = statements_of(spies[0])
    assert len(sent) == 1
    assert all(" LIMIT " not in statement for statement in sent)
    assert "pg_catalog.pg_description" in sent[0]


def test_every_user_schema_is_exported_without_the_system_schemas(
    schema: str, run_export: Callable[..., Outcome], tmp_path: Path
) -> None:
    path = tmp_path / "all.json"
    outcome = run_export("-o", str(path))

    assert outcome.code == 0, outcome.output
    schemas = {table["schema"] for table in json.loads(path.read_text("utf-8"))["tables"]}
    assert {"public", schema} <= schemas
    assert schemas.isdisjoint({"pg_catalog", "information_schema", "pg_toast"})
