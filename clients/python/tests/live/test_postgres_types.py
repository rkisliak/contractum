"""The PostgreSQL type matrix against real servers 14 to 18: catalog types, sample values, skips.

Each image gets its own container (``start_postgres`` in ``tests/live/conftest.py``), with
``public.typed`` (one column per type of the matrix, one row of values and one row of nulls) and
``public.odd`` (an integer plus unreferenced xml and point columns).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
import yaml
from support.auth import run_main
from support.drivers import require_driver

from contractum.sources.live import typemap
from contractum.sources.live.limits import SampleLimits
from contractum.sources.live.spec import parse_source

psycopg = require_driver("psycopg")

from contractum.sources.live.postgres import PostgresSource  # noqa: E402  (postgres extra)

IMAGES = ("postgres:14", "postgres:15", "postgres:16", "postgres:17", "postgres:18")
KEY = uuid.UUID("0b6c1f3e-6f8a-4c7b-9a51-2d4e8f9a7c10")

# Column -> (SQL type, a value literal, the Arrow type of the catalog, the Arrow type of a sample)
MATRIX: dict[str, tuple[str, str, pa.DataType, pa.DataType]] = {
    "c_smallint": ("smallint", "7", pa.int16(), pa.int16()),
    "c_integer": ("integer", "70000", pa.int32(), pa.int32()),
    "c_bigint": ("bigint", "9000000000", pa.int64(), pa.int64()),
    "c_num122": ("numeric(12,2)", "1234.50", pa.decimal128(12, 2), pa.decimal128(12, 2)),
    "c_num405": ("numeric(40,5)", "1.5", pa.null(), pa.null()),
    "c_num": ("numeric", "123.4500", pa.string(), pa.decimal128(7, 4)),
    "c_num100": ("numeric(10,0)", "42", pa.int64(), pa.int64()),
    "c_num300": ("numeric(30,0)", "1" * 25, pa.decimal128(30, 0), pa.decimal128(30, 0)),
    "c_uuid": ("uuid", f"'{KEY}'", pa.string(), pa.string()),
    "c_json": ("json", """'{"b": 1, "a": [true, null]}'""", pa.string(), pa.string()),
    "c_jsonb": ("jsonb", """'{"b": 1, "a": "x"}'""", pa.string(), pa.string()),
    "c_inet": ("inet", "'10.1.2.3/24'", pa.string(), pa.string()),
    "c_mood": ("mood", "'happy'", pa.string(), pa.string()),
    "c_money": ("money", "12.5", pa.string(), pa.string()),
    "c_interval": ("interval", "'1 day 2 hours'", pa.string(), pa.string()),
    "c_intarr": ("integer[]", "'{1,2,3}'", pa.list_(pa.int32()), pa.list_(pa.int32())),
    "c_textarr": ("text[]", "'{a,b}'", pa.list_(pa.string()), pa.list_(pa.string())),
    "c_ts": ("timestamp", "'2026-01-02 03:04:05'", pa.timestamp("us"), pa.timestamp("us")),
    "c_tstz": (
        "timestamptz",
        "'2026-01-02 03:04:05+00'",
        pa.timestamp("us", tz="UTC"),
        pa.timestamp("us", tz="UTC"),
    ),
    "c_date": ("date", "'2026-01-02'", pa.date32(), pa.date32()),
    "c_bool": ("boolean", "true", pa.bool_(), pa.bool_()),
    "c_xml": ("xml", "'<a/>'", pa.null(), pa.null()),
}
EXPECTED_VALUES: dict[str, Any] = {
    "c_smallint": 7,
    "c_integer": 70000,
    "c_bigint": 9_000_000_000,
    "c_num122": Decimal("1234.50"),
    "c_num405": None,
    "c_num": Decimal("123.4500"),
    "c_num100": 42,
    "c_num300": Decimal("1" * 25),
    "c_uuid": str(KEY),
    "c_json": '{"a": [true, null], "b": 1}',
    "c_jsonb": '{"a": "x", "b": 1}',
    "c_inet": "10.1.2.3/24",
    "c_mood": "happy",
    "c_intarr": [1, 2, 3],
    "c_textarr": ["a", "b"],
    "c_ts": datetime(2026, 1, 2, 3, 4, 5),
    "c_tstz": datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    "c_date": date(2026, 1, 2),
    "c_bool": True,
    "c_xml": None,
}
NOT_COMPARABLE = {"c_num405", "c_xml"}


def _setup() -> list[Any]:
    sql = psycopg.sql

    def joined(parts: Iterator[str]) -> Any:
        return sql.SQL(", ").join(sql.SQL(part) for part in parts)

    columns = joined(f"{name} {spec[0]}" for name, spec in MATRIX.items())
    values = joined(spec[1] for spec in MATRIX.values())
    nulls = joined("NULL" for _ in MATRIX)
    return [
        sql.SQL("CREATE TYPE public.mood AS ENUM ('happy', 'sad')"),
        sql.SQL("CREATE TABLE public.typed ({})").format(columns),
        sql.SQL("INSERT INTO public.typed VALUES ({})").format(values),
        sql.SQL("INSERT INTO public.typed VALUES ({})").format(nulls),
        sql.SQL("CREATE TABLE public.odd (id integer NOT NULL, doc xml, pos point)"),
        sql.SQL("INSERT INTO public.odd VALUES (1, '<a/>', '(1,2)'), (2, NULL, '(3,4)')"),
    ]


@pytest.fixture(scope="module", params=IMAGES)
def server(
    request: pytest.FixtureRequest,
    start_postgres: Callable[[str], AbstractContextManager[dict[str, Any]]],
) -> Iterator[dict[str, Any]]:
    """One container per image, with the tables of this module."""
    with start_postgres(request.param) as found:
        with psycopg.connect(
            host=found["host"],
            port=found["port"],
            dbname="postgres",
            user="postgres",
            password=found["password"],
            autocommit=True,
        ) as conn:
            for statement in _setup():
                conn.execute(statement)
        yield found


@pytest.fixture
def source(server: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Iterator[PostgresSource]:
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", server["password"])
    url = f"postgresql://postgres@{server['host']}:{server['port']}/postgres"
    with PostgresSource(parse_source(url)) as opened:
        yield opened


def test_the_catalog_gives_the_golden_types(source: PostgresSource) -> None:
    ref = source.resolve(["public.typed"])

    schema = source.schema(ref)

    assert {field.name: field.type for field in schema} == {
        name: arrow for name, (_, _, arrow, _) in MATRIX.items()
    }
    for name in NOT_COMPARABLE:
        assert not typemap.readable(schema.field(name))
    assert schema.field("c_xml").metadata[typemap.NATIVE_TYPE_KEY] == b"xml"


def test_the_sample_gives_the_same_types_and_intact_values(source: PostgresSource) -> None:
    ref = source.resolve(["public.typed"])

    read = source.read(ref, list(MATRIX), SampleLimits(10, 60))

    assert read.rows_read == 2
    assert not read.partial
    assert {field.name: field.type for field in read.table.schema} == {
        name: arrow for name, (_, _, _, arrow) in MATRIX.items()
    }
    first, second = read.table.to_pylist()
    for name, expected in EXPECTED_VALUES.items():
        assert first[name] == expected, name
    assert json.loads(first["c_json"]) == {"a": [True, None], "b": 1}
    assert first["c_money"].endswith("12.50")
    assert "1 day" in first["c_interval"]
    assert all(value is None for value in second.values())


@pytest.mark.parametrize("schema_only", [True, False])
def test_unmapped_columns_never_abort(
    server: dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    schema_only: bool,
) -> None:
    contract = tmp_path / "odd.yaml"
    contract.write_text(
        yaml.safe_dump(
            {
                "apiVersion": "v3.2.0",
                "kind": "DataContract",
                "id": "shop.odd",
                "version": "1.0.0",
                "status": "active",
                "schema": [
                    {
                        "name": "odd",
                        "physicalName": "odd",
                        "logicalType": "object",
                        "properties": [{"name": "id", "logicalType": "integer", "required": True}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", server["password"])
    url = f"postgresql://postgres@{server['host']}:{server['port']}/postgres"
    argv = ["test", "--source", url, "--contract-file", str(contract), "--json", "-"]
    if schema_only:
        argv.append("--schema-only")

    outcome = run_main(argv, capsys=capsys, monkeypatch=monkeypatch)

    assert outcome.code == 0, outcome.output
    report = json.loads(outcome.stdout)
    extra = next(check for check in report["checks"] if check["rule"] == "extra_columns")
    assert extra["status"] == "warning"
    assert "doc (type not comparable: native type xml (postgres))" in extra["message"]
    assert "pos (type not comparable: native type point (postgres))" in extra["message"]
    assert report["summary"]["failed"] == 0
