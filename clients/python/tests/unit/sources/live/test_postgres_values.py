"""PostgreSQL values as Arrow: text conversion of awkward types, nulls for uncomparable columns."""

from __future__ import annotations

import ipaddress
import uuid
from datetime import timedelta
from decimal import Decimal

import pyarrow as pa
import pytest
from support.drivers import require_driver

from contractum.errors import DataLoadError
from contractum.sources.live import typemap

require_driver("psycopg")

from contractum.sources.live import postgres  # noqa: E402 - after the driver check


def _field(native: str) -> pa.Field:
    return typemap.map_type("postgres", native, True, name="c")


def test_uuid_inet_money_and_interval_values_become_their_text() -> None:
    key = uuid.UUID("12345678-1234-5678-1234-567812345678")

    assert postgres._column(_field("uuid"), [key, None]).to_pylist() == [str(key), None]
    assert postgres._column(
        _field("inet"), [ipaddress.ip_interface("10.1.2.3/24")]
    ).to_pylist() == ["10.1.2.3/24"]
    assert postgres._column(_field("money"), ["$1.50"]).to_pylist() == ["$1.50"]
    assert postgres._column(_field("interval"), [timedelta(days=1)]).to_pylist() == [
        "1 day, 0:00:00"
    ]


def test_json_values_become_sorted_json_text() -> None:
    values = [{"b": 1, "a": [True, None]}, "text", 3, None]

    assert postgres._column(_field("jsonb"), values).to_pylist() == [
        '{"a": [true, null], "b": 1}',
        '"text"',
        "3",
        None,
    ]


def test_array_items_are_converted_one_by_one() -> None:
    key = uuid.UUID(int=1)

    column = postgres._column(_field("uuid[]"), [[key, None], None])

    assert column.type == pa.list_(pa.string())
    assert column.to_pylist() == [[str(key), None], None]


def test_an_enum_label_and_an_unbounded_numeric_arrive_as_text() -> None:
    enum = typemap.postgres_mapping("mood", "E", "e", -1, None, -1).field("c", True, "postgres")

    assert postgres._column(enum, ["happy"]).to_pylist() == ["happy"]
    assert postgres._column(_field("numeric"), [Decimal("1.50")]).to_pylist() == ["1.50"]


def test_a_column_that_is_not_comparable_gives_nulls() -> None:
    column = postgres._column(_field("xml"), ["<a/>", None])

    assert column.type == pa.null()
    assert column.null_count == 2


def test_a_scale_zero_numeric_arrives_as_int64() -> None:
    assert postgres._column(_field("numeric(10,0)"), [Decimal(7)]).to_pylist() == [7]


def test_a_value_that_does_not_fit_names_the_column() -> None:
    field = _field("numeric(12,2)")
    values = [Decimal("NaN")]
    with pytest.raises(DataLoadError, match="'c'"):
        postgres._column(field, values)
