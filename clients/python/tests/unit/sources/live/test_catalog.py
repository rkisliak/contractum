"""The catalog export model and writer: only names, types, nullability and comments, never a value.

The document's key set is pinned, every key at every depth is checked against the names a value,
a sample or a connection setting would use, comments are cut, and the writer keeps an existing
file unless forced and replaces it atomically. ``SqlSource.catalog`` is checked over a fake adapter.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from support.live_catalog import ORDERS, FakeCatalogAdapter

from contractum.errors import SourceError, UsageError
from contractum.sources.live.catalog import (
    CATALOG_FORMAT,
    CATALOG_VERSION,
    MAX_COMMENT_CHARS,
    CatalogAdapter,
    CatalogColumn,
    CatalogSource,
    build_catalog,
    write_catalog,
)
from contractum.sources.live.sqlbase import SqlSource

_AT = datetime(2026, 12, 1, 9, 30, 15, 123456, tzinfo=UTC)
_FORBIDDEN = frozenset(
    {
        "value",
        "values",
        "sample",
        "samples",
        "examples",
        "host",
        "user",
        "password",
        "database",
    }
)


def _keys(node: Any) -> set[str]:
    if isinstance(node, dict):
        found = set(node)
        for child in node.values():
            found |= _keys(child)
        return found
    if isinstance(node, list):
        return set().union(*(_keys(child) for child in node)) if node else set()
    return set()


def test_the_document_holds_exactly_the_documented_fields() -> None:
    document = build_catalog("postgres", ORDERS, _AT)

    assert set(document) == {"format", "version", "generated_at", "source", "tables"}
    assert document["format"] == CATALOG_FORMAT == "contractum-catalog"
    assert document["version"] == CATALOG_VERSION == 1
    assert document["generated_at"] == "2026-12-01T09:30:15Z"
    assert document["source"] == {"adapter": "postgres"}
    assert [(t["schema"], t["name"]) for t in document["tables"]] == [
        ("sales", "orders"),
        ("sales", "customers"),
    ]
    for table in document["tables"]:
        assert set(table) == {"schema", "name", "columns"}
        for column in table["columns"]:
            assert set(column) == {"name", "type", "nullable", "comment"}
    assert document["tables"][0]["columns"] == [
        {"name": "id", "type": "bigint", "nullable": False, "comment": "Order key"},
        {"name": "amount", "type": "numeric(12,2)", "nullable": True, "comment": None},
    ]


def test_no_key_at_any_depth_names_a_value_or_a_connection_setting() -> None:
    assert _keys(build_catalog("postgres", ORDERS, _AT)) & _FORBIDDEN == set()


def test_the_time_is_written_in_utc() -> None:
    local = _AT.astimezone(timezone(timedelta(hours=3)))
    assert build_catalog("postgres", (), local)["generated_at"] == "2026-12-01T09:30:15Z"


def test_a_long_comment_is_cut_and_a_missing_one_stays_null() -> None:
    long = CatalogColumn("s", "t", "c", "text", True, "x" * (MAX_COMMENT_CHARS + 50))
    none = CatalogColumn("s", "t", "d", "text", True, None)
    columns = build_catalog("postgres", (long, none), _AT)["tables"][0]["columns"]
    assert columns[0]["comment"] == "x" * MAX_COMMENT_CHARS
    assert columns[1]["comment"] is None


def test_a_hostile_name_is_kept_as_plain_text() -> None:
    hostile = CatalogColumn('s"; DROP', "=cmd|'/c calc'!A1", "a;b'\"c", "text", True, "-- x")
    document = build_catalog("postgres", (hostile,), _AT)
    table = document["tables"][0]
    assert (table["schema"], table["name"]) == ('s"; DROP', "=cmd|'/c calc'!A1")
    assert table["columns"][0]["name"] == "a;b'\"c"


def test_write_catalog_writes_sorted_utf8_json(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    document = build_catalog("postgres", ORDERS, _AT)
    write_catalog(path, document, force=False)

    text = path.read_text(encoding="utf-8")
    assert json.loads(text) == document
    assert text == json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    assert [p.name for p in tmp_path.iterdir()] == ["catalog.json"]


def test_write_catalog_keeps_an_existing_file_without_force(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    path.write_text("keep me", encoding="utf-8")
    with pytest.raises(UsageError) as caught:
        write_catalog(path, build_catalog("postgres", ORDERS, _AT), force=False)
    assert caught.value.hint == "pass --force to replace it"
    assert path.read_text(encoding="utf-8") == "keep me"


def test_write_catalog_with_force_replaces_the_file_through_a_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "catalog.json"
    path.write_text("old", encoding="utf-8")
    renames: list[tuple[str, str]] = []
    real = os.replace

    def replace(src: Any, dst: Any) -> None:
        renames.append((str(Path(src).parent), str(dst)))
        real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    write_catalog(path, build_catalog("postgres", ORDERS, _AT), force=True)

    assert renames == [(str(tmp_path), str(path))]
    assert json.loads(path.read_text(encoding="utf-8"))["format"] == "contractum-catalog"


def test_write_catalog_refuses_a_directory(tmp_path: Path) -> None:
    with pytest.raises(UsageError):
        write_catalog(tmp_path, build_catalog("postgres", (), _AT), force=True)


def test_a_sql_source_exports_through_its_adapter_under_a_deadline() -> None:
    adapter = FakeCatalogAdapter()
    source = SqlSource(adapter)

    assert isinstance(adapter, CatalogAdapter)
    assert isinstance(source, CatalogSource)
    assert source.catalog("sales", 30) == list(ORDERS)
    assert adapter.calls == ["connect", "limit 30", "catalog sales"]


def test_a_catalog_past_the_column_limit_stops_with_a_clear_error() -> None:
    source = SqlSource(FakeCatalogAdapter())
    with pytest.raises(SourceError) as caught:
        source.catalog(None, max_columns=2)
    assert caught.value.code == "truncated-catalog"
    assert "--schema" in (caught.value.hint or "")


def test_a_column_limit_below_one_is_refused_before_connecting() -> None:
    adapter = FakeCatalogAdapter()
    source = SqlSource(adapter)
    with pytest.raises(UsageError):
        source.catalog(None, max_columns=0)
    assert adapter.calls == []


def test_an_adapter_without_a_catalog_read_is_refused() -> None:
    no_catalog = cast(Any, SimpleNamespace(label="FakeSQL"))
    source = SqlSource(no_catalog)
    with pytest.raises(UsageError):
        source.catalog(None)


def test_a_driver_error_is_cleaned_of_the_secret(canary_token: str, assert_no_secret: Any) -> None:
    adapter = FakeCatalogAdapter(
        error=RuntimeError(f"denied for {canary_token}"), secret=canary_token
    )
    source = SqlSource(adapter)
    with pytest.raises(SourceError) as caught:
        source.catalog(None)
    assert caught.value.code == "refused-statement"
    assert caught.value.__cause__ is None
    assert_no_secret(str(caught.value), canary_token)


def test_ctrl_c_during_the_export_cancels_and_closes() -> None:
    adapter = FakeCatalogAdapter(error=KeyboardInterrupt())
    source = SqlSource(adapter)
    with pytest.raises(KeyboardInterrupt):
        source.catalog(None)
    assert adapter.calls[-2:] == ["cancel", "close"]
    assert source.closed
