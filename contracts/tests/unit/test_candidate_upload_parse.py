"""Reading a candidate source: catalog files, JSON arrays, CSV, caps, formula safety, row errors."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest
from dc_contracts.glossary.upload_io import (
    CSV_MEDIA_TYPE,
    JSON_MEDIA_TYPE,
    ImportMediaTypeRefused,
    ImportUnreadable,
)
from dc_contracts.glossary.uploads import (
    CATALOG_INVALID,
    CONTROL_CHARACTER,
    DUPLICATE_COLUMN,
    FORMULA_START,
    MAX_TABLES,
    NAME_NO_LETTER,
    NOT_A_SOURCE,
    NOT_TEXT,
    NULLABLE_INVALID,
    REQUIRED,
    ROW_NOT_OBJECT,
    TOO_LONG,
    UNKNOWN_FIELD,
    ParsedSource,
    RowError,
    UploadCaps,
    UploadTooLarge,
    _extra_errors,
    _Raw,
    parse_candidate_source,
)
from dc_contracts.settings import ContractsSettings
from dc_odcs.terms import MAX_MATCH_KEY_CHARS, match_key
from pydantic import ValidationError

pytestmark = pytest.mark.unit

CAPS = UploadCaps(max_rows=5000)
GOLDEN = (
    Path(__file__).resolve().parents[3]
    / "clients/python/tests/fixtures/catalog/contractum-catalog-v1.json"
)
PLANTED = "Zq7PlantedCellValue"


def golden_bytes() -> bytes:
    return GOLDEN.read_bytes()


def parse_json(document: Any, caps: UploadCaps = CAPS) -> ParsedSource:
    return parse_candidate_source(json.dumps(document).encode(), JSON_MEDIA_TYPE, caps)


def parse_csv(text: str, caps: UploadCaps = CAPS) -> ParsedSource:
    return parse_candidate_source(text.encode(), CSV_MEDIA_TYPE, caps)


def kept(parsed: ParsedSource) -> list[tuple[str | None, str, str]]:
    return [(c.table, c.column, c.physical_type) for c in parsed.columns]


def problems(parsed: ParsedSource) -> list[tuple[int, str | None, str]]:
    return [(e.row, e.field, e.problem) for e in parsed.errors]


def catalog(columns: list[dict[str, Any]], **table: Any) -> dict[str, Any]:
    return {
        "format": "contractum-catalog",
        "version": 1,
        "generated_at": "2026-12-01T00:00:00Z",
        "source": {"adapter": "postgres"},
        "tables": [{"schema": "sales", "name": "orders", "columns": columns, **table}],
    }


def golden_rows() -> list[dict[str, Any]]:
    document = json.loads(golden_bytes())
    return [
        {"table": f"{t['schema']}.{t['name']}", "column": c["name"], "type": c["type"]}
        for t in document["tables"]
        for c in t["columns"]
    ]


def test_the_sdk_golden_catalog_file_is_accepted_unchanged() -> None:
    parsed = parse_candidate_source(golden_bytes(), JSON_MEDIA_TYPE, CAPS)
    assert parsed.errors == ()
    assert parsed.row_count == parsed.ready == 7
    assert ("glossary_export.Order Lines", "sku", "char(12)") in kept(parsed)
    by_column = {c.column: c for c in parsed.columns}
    assert by_column["customer_id"].key == "customer id"
    assert by_column["customer_id"].type_family == "integer"
    assert by_column["tags"].type_family == "array"
    assert by_column["created_at"].type_family == "timestamp"
    # Nullability and comments are read, never kept.
    assert "Stock keeping unit" not in repr(parsed)


def test_a_json_array_and_a_csv_file_parse_to_the_same_rows() -> None:
    rows = golden_rows()
    from_catalog = parse_candidate_source(golden_bytes(), JSON_MEDIA_TYPE, CAPS)
    from_json = parse_json(rows)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=["Table", " COLUMN ", "type"])
    writer.writeheader()
    for row in rows:
        writer.writerow({"Table": row["table"], " COLUMN ": row["column"], "type": row["type"]})
    from_csv = parse_csv(out.getvalue())
    assert kept(from_catalog) == kept(from_json) == kept(from_csv)
    assert from_catalog.content_sha256 == from_json.content_sha256 == from_csv.content_sha256


def test_table_is_optional_and_nullable_and_comment_are_read() -> None:
    parsed = parse_csv(
        "column,type,nullable,comment\ncustomer_id,bigint,yes,The key\nemail,text,FALSE,\n"
    )
    assert parsed.errors == ()
    assert kept(parsed) == [(None, "customer_id", "bigint"), (None, "email", "text")]
    bad = parse_csv("column,type,nullable\nid,int,maybe\n")
    assert problems(bad) == [(1, "nullable", NULLABLE_INVALID)]
    json_bad = parse_json([{"column": "id", "type": "int", "nullable": "yes"}])
    assert problems(json_bad) == [(1, "nullable", NULLABLE_INVALID)]


@pytest.mark.parametrize(
    "document",
    [
        {**catalog([]), "samples": [1]},
        {**catalog([]), "format": "other"},
        {**catalog([]), "version": 2},
        catalog([], rows=10),
        {"format": "contractum-catalog"},
    ],
)
def test_a_catalog_file_with_an_unknown_or_wrong_top_level_part_is_unreadable(
    document: dict[str, Any],
) -> None:
    with pytest.raises(ImportUnreadable) as caught:
        parse_json(document)
    assert caught.value.detail == CATALOG_INVALID


def test_unknown_column_fields_and_values_are_row_errors_without_echo() -> None:
    parsed = parse_json(
        catalog(
            [
                {"name": "id", "type": "int", "sample": PLANTED},
                {"name": "email", "type": "text", "values": [PLANTED]},
                {"name": "ok", "type": "text"},
            ]
        )
    )
    assert problems(parsed) == [(1, None, UNKNOWN_FIELD), (2, None, UNKNOWN_FIELD)]
    assert kept(parsed) == [("sales.orders", "ok", "text")]
    assert PLANTED not in repr(parsed.errors)
    plain = parse_json([{"column": "id", "type": "int", "max": PLANTED}, "x"])
    assert problems(plain) == [(1, None, UNKNOWN_FIELD), (2, None, ROW_NOT_OBJECT)]


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r", "＝", " ="])
def test_a_cell_that_starts_like_a_formula_is_a_row_error_and_never_kept(start: str) -> None:
    value = f"{start}HYPERLINK({PLANTED})"
    for field in ("table", "column", "type"):
        row = {"table": "t", "column": "c", "type": "text", field: value}
        parsed = parse_json([row])
        assert problems(parsed) == [(1, field, FORMULA_START)]
        assert parsed.columns == ()
        assert PLANTED not in repr(parsed)


@pytest.mark.parametrize("char", ["\x07", "\n", "\u202e", "\u2028", "\x85"])
def test_a_control_character_inside_a_cell_is_a_row_error(char: str) -> None:
    parsed = parse_json([{"column": f"cust{char}id", "type": "text"}])
    assert problems(parsed) == [(1, "column", CONTROL_CHARACTER)]


def test_a_formula_in_a_csv_cell_is_refused_too() -> None:
    parsed = parse_csv(f'column,type\n"=cmd|{PLANTED}",text\n" @x",text\nok,text\n')
    assert problems(parsed) == [(1, "column", FORMULA_START), (2, "column", FORMULA_START)]
    assert kept(parsed) == [(None, "ok", "text")]


def test_a_catalog_table_problem_marks_every_column_of_that_table() -> None:
    parsed = parse_json(
        catalog([{"name": "a", "type": "int"}, {"name": "b", "type": "int"}], name="=bad")
    )
    assert problems(parsed) == [(1, "table", FORMULA_START), (2, "table", FORMULA_START)]
    long_schema = parse_json(catalog([{"name": "a", "type": "int"}], schema="s" * 250))
    assert problems(long_schema) == [(1, "table", TOO_LONG["table"])]


def test_required_lengths_types_and_names() -> None:
    parsed = parse_json(
        [
            {"column": "", "type": "text"},
            {"column": "a" * 129, "type": "text"},
            {"column": "id3", "type": "t" * 129},
            {"table": "x" * 257, "column": "id4", "type": "int"},
            {"column": "id5", "type": "int", "comment": "c" * 1001},
            {"column": "___", "type": "int"},
            {"column": 5, "type": "int"},
            {"type": "int"},
        ]
    )
    assert problems(parsed) == [
        (1, "column", REQUIRED),
        (2, "column", TOO_LONG["column"]),
        (3, "type", TOO_LONG["type"]),
        (4, "table", TOO_LONG["table"]),
        (5, "comment", TOO_LONG["comment"]),
        (6, "column", NAME_NO_LETTER),
        (7, "column", NOT_TEXT),
        (8, "column", REQUIRED),
    ]
    assert parsed.ready == 0


def test_duplicate_table_and_column_rows_are_both_reported() -> None:
    parsed = parse_json(
        [
            {"table": "t", "column": "id", "type": "int"},
            {"table": "u", "column": "id", "type": "int"},
            {"table": "t", "column": "id", "type": "bigint"},
        ]
    )
    assert problems(parsed) == [(1, "column", DUPLICATE_COLUMN), (3, "column", DUPLICATE_COLUMN)]
    assert kept(parsed) == [("u", "id", "int")]


def test_row_and_table_caps_are_413() -> None:
    rows = [{"column": f"c{i}", "type": "int"} for i in range(4)]
    with pytest.raises(UploadTooLarge) as caught:
        parse_json(rows, UploadCaps(max_rows=3))
    assert caught.value.status == 413
    assert parse_json(rows, UploadCaps(max_rows=4)).ready == 4
    tables = [{"table": f"t{i}", "column": "id", "type": "int"} for i in range(MAX_TABLES + 1)]
    with pytest.raises(UploadTooLarge):
        parse_json(tables)
    document = catalog([])
    document["tables"] = [
        {"schema": None, "name": f"t{i}", "columns": []} for i in range(MAX_TABLES + 1)
    ]
    with pytest.raises(UploadTooLarge):
        parse_json(document)


@pytest.mark.parametrize(
    "body",
    [b"\xff\xfe column", b"column,type\nid\x00,int\n", b'"broken', b"", b"column,type\n"],
)
def test_unreadable_csv_files(body: bytes) -> None:
    with pytest.raises(ImportUnreadable):
        parse_candidate_source(body, CSV_MEDIA_TYPE, CAPS)


def test_csv_header_problems_never_echo_the_header() -> None:
    with pytest.raises(ImportUnreadable) as caught:
        parse_csv(f"column,type,{PLANTED}\nid,int,x\n")
    assert PLANTED not in caught.value.detail
    with pytest.raises(ImportUnreadable):
        parse_csv("table,type\nt,int\n")
    with pytest.raises(ImportUnreadable):
        parse_csv("column,type,type\nid,int,int\n")


def test_extra_csv_cells_are_a_row_error() -> None:
    parsed = parse_csv("column,type\nid,int,surplus\n")
    assert parsed.row_count == 1
    assert parsed.ready == 0
    assert parsed.errors[0].row == 1
    assert parsed.errors[0].field is None


@pytest.mark.parametrize("body", [b"42", b'"text"', b"[1,", b'{"a": 1, "a": 2}'])
def test_unreadable_json_files(body: bytes) -> None:
    with pytest.raises(ImportUnreadable) as caught:
        parse_candidate_source(body, JSON_MEDIA_TYPE, CAPS)
    if body in (b"42", b'"text"'):
        assert caught.value.detail == NOT_A_SOURCE


def test_an_empty_array_and_an_unsupported_media_type() -> None:
    with pytest.raises(ImportUnreadable):
        parse_json([])
    with pytest.raises(ImportMediaTypeRefused):
        parse_candidate_source(b"x", "text/plain", CAPS)


def test_upload_settings_default_and_must_be_positive() -> None:
    settings = ContractsSettings()
    assert settings.glossary_candidate_upload_max_bytes == 1048576
    assert settings.glossary_candidate_upload_max_rows == 5000
    for field in ("glossary_candidate_upload_max_bytes", "glossary_candidate_upload_max_rows"):
        with pytest.raises(ValidationError):
            ContractsSettings(**{field: 0})


def test_a_long_key_is_cut_like_a_term_key_so_it_fits_its_index() -> None:
    # 128 characters whose key is longer than a column name may be: letters, digits and a
    # casefold that adds a character.
    name = "\u01301" * 64
    parsed = parse_json([{"column": name, "type": "int"}])
    [column] = parsed.columns
    assert column.key == match_key(name)
    assert len(column.key) <= MAX_MATCH_KEY_CHARS


@pytest.mark.parametrize("field", ["table", "column", "type"])
def test_a_lone_surrogate_is_a_row_error_not_a_failing_upload(field: str) -> None:
    row = {"table": "t", "column": "c", "type": "int", field: "a\ud800"}
    parsed = parse_candidate_source(json.dumps([row]).encode(), JSON_MEDIA_TYPE, CAPS)
    assert [error.problem for error in parsed.errors] == [CONTROL_CHARACTER]
    assert parsed.columns == ()
    assert parsed.content_sha256


def test_a_catalog_column_that_is_not_an_object_is_a_row_error() -> None:
    parsed = parse_json(catalog(["just text"]))  # type: ignore[list-item]
    assert problems(parsed) == [(1, None, ROW_NOT_OBJECT)]
    assert parsed.row_count == 1


def test_a_comment_that_is_not_text_is_refused_even_past_the_row_models() -> None:
    # The row models already refuse it, so the cell check is asked directly.
    raw = _Raw(row=3, table=None, column="a", type="int", nullable=None, comment=7)
    assert _extra_errors(raw) == [RowError(3, "comment", NOT_TEXT)]
