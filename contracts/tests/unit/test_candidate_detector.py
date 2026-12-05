"""The detector's pure parts: what it reads from a document, and the type families."""

from __future__ import annotations

from typing import Any

import pytest
from dc_contracts.glossary.candidates import TYPE_FAMILIES, type_family
from dc_contracts.glossary.detector import (
    CandidateDetector,
    _caused_by_document,
    extract_columns,
)
from dc_contracts.settings import ContractsSettings
from dc_odcs.terms import MAX_MATCH_KEY_CHARS, match_key
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError, OperationalError

pytestmark = pytest.mark.unit


class _Driver(Exception):
    def __init__(self, sqlstate: str | None) -> None:
        super().__init__("driver")
        self.sqlstate = sqlstate


def _db_error(kind: type[DBAPIError], sqlstate: str | None) -> DBAPIError:
    return kind("INSERT", None, _Driver(sqlstate))


class _Tripwire(dict[str, Any]):
    """A property mapping that fails the test when a forbidden key is read."""

    FORBIDDEN = frozenset({"examples", "quality", "customProperties", "authoritativeDefinitions"})

    def get(self, key: str, default: Any = None) -> Any:
        assert key not in self.FORBIDDEN, key
        return super().get(key, default)

    def __getitem__(self, key: str) -> Any:
        assert key not in self.FORBIDDEN, key
        return super().__getitem__(key)


def test_extract_columns_reads_names_types_and_descriptions_only() -> None:
    prop = _Tripwire(
        name="customer_email",
        logicalType="string",
        physicalType="varchar(320)",
        description="Where we write to the customer.",
        examples=["someone@example.com"],
        quality=[{"rule": "nullCheck"}],
    )
    document = {"schema": [{"name": "customers", "properties": [prop]}]}
    [column] = extract_columns(document)
    assert column.name == "customer_email"
    assert column.key == "customer email"
    assert column.table_name == "customers"
    assert column.pointer == "/schema/0/properties/0"
    assert (column.logical_type, column.physical_type) == ("string", "varchar(320)")
    assert column.description == "Where we write to the customer."
    assert "someone@example.com" not in repr(column)
    assert column.type_family == "string"


def test_nested_properties_are_found_and_unnamed_ones_skipped() -> None:
    document = {
        "schema": [
            {
                "name": "orders",
                "properties": [
                    {"name": "address", "logicalType": "object", "properties": [{"name": "Zip"}]},
                    {"logicalType": "string"},
                    {"name": "   "},
                    {"name": "x" * 600},
                ],
            },
            {"name": "lines", "properties": [{"name": "OrderID", "physicalType": "bigint"}]},
        ]
    }
    columns = extract_columns(document)
    assert [(c.table_name, c.name, c.key) for c in columns] == [
        ("orders", "address", "address"),
        ("orders", "Zip", "zip"),
        ("lines", "OrderID", "order id"),
    ]
    assert columns[2].type_family == "integer"


def test_descriptions_are_cut_at_1000_characters() -> None:
    document = {"schema": [{"name": "t", "properties": [{"name": "a", "description": "d" * 5000}]}]}
    [column] = extract_columns(document)
    assert column.description == "d" * 1000


def test_a_key_is_cut_like_a_term_key_so_it_fits_its_index() -> None:
    name = "\U00020000" * 400
    document = {"schema": [{"name": "t", "properties": [{"name": name}]}]}
    [column] = extract_columns(document)
    assert column.name == name
    assert column.key == match_key(name)
    assert len(column.key) == MAX_MATCH_KEY_CHARS


@pytest.mark.parametrize(
    ("error", "skipped"),
    [
        (_db_error(DataError, None), True),
        (_db_error(OperationalError, "54000"), True),
        (_db_error(IntegrityError, "23505"), True),
        (UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed"), True),
        (_db_error(OperationalError, "40P01"), False),
        (_db_error(OperationalError, None), False),
        (RuntimeError("a bug"), False),
    ],
    ids=["data", "index row size", "constraint", "surrogate", "deadlock", "connection", "bug"],
)
def test_only_an_error_of_the_document_itself_skips_a_version(
    error: Exception, skipped: bool
) -> None:
    assert _caused_by_document(error) is skipped


def test_any_shape_is_accepted() -> None:
    assert extract_columns(None) == []
    assert extract_columns({"schema": "nope"}) == []
    assert (
        extract_columns({"schema": [None, {"properties": [{"name": "a"}]}]})[0].table_name is None
    )


@pytest.mark.parametrize(
    ("logical", "physical", "family"),
    [
        ("string", "bigint", "string"),
        ("Integer", None, "integer"),
        (None, "VARCHAR(20)", "string"),
        (None, "text", "string"),
        (None, "char(2)", "string"),
        (None, "int", "integer"),
        (None, "bigint", "integer"),
        (None, "smallint", "integer"),
        (None, "numeric(10,2)", "number"),
        (None, "decimal", "number"),
        (None, "float8", "number"),
        (None, "double precision", "number"),
        (None, "real", "number"),
        (None, "bool", "boolean"),
        (None, "date", "date"),
        (None, "timestamp with time zone", "timestamp"),
        (None, "datetime2", "timestamp"),
        (None, "time", "time"),
        (None, "jsonb", "object"),
        (None, "VARIANT", "object"),
        (None, "array<string>", "array"),
        (None, "text[]", "array"),
        (None, "geometry", "unknown"),
        ("nonsense", None, "unknown"),
        (None, None, "unknown"),
    ],
)
def test_type_family(logical: str | None, physical: str | None, family: str) -> None:
    assert type_family(logical, physical) == family
    assert family in TYPE_FAMILIES


class _DeadConnection:
    async def execute(self, _statement: Any) -> Any:
        raise ConnectionError("server closed the connection")


async def test_a_lock_connection_that_no_longer_answers_is_closed_and_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[object] = []

    async def close(conn: object) -> None:
        closed.append(conn)

    detector = CandidateDetector(None, ContractsSettings())  # type: ignore[arg-type]
    monkeypatch.setattr(detector, "_close_lock", close)
    dead = _DeadConnection()
    assert await detector._live_lock(dead) is None  # type: ignore[arg-type]
    assert closed == [dead]
