"""Reading a glossary import file: strict UTF-8, CSV or JSON, caps, and value-free row errors."""

from __future__ import annotations

import json
from typing import Any

import pytest
from dc_contracts.glossary.importer import (
    CSV_MEDIA_TYPE,
    DUPLICATE_NAME,
    FIELD_PROBLEMS,
    FIELD_SIZE_LIMIT,
    IMPORT_COLUMNS,
    JSON_MEDIA_TYPE,
    NAME_NO_LETTER,
    NUL_VALUE,
    REQUIRED,
    ROW_NOT_OBJECT,
    UNKNOWN_FIELD,
    ImportCaps,
    ImportMediaTypeRefused,
    ImportTooManyRows,
    ImportUnreadable,
    ParsedImport,
    RowError,
    media_type_of,
    parse_import,
    sort_errors,
)
from dc_contracts.settings import ContractsSettings
from dc_odcs.loader import MAX_NESTING_DEPTH
from pydantic import ValidationError

pytestmark = pytest.mark.unit

CAPS = ImportCaps(max_rows=500)
HEADER = ",".join(IMPORT_COLUMNS)
# A value planted in every refused cell: no error or refusal may ever contain it.
PLANTED = "Zq7SecretCellValue"


def csv_parse(text: str, caps: ImportCaps = CAPS) -> ParsedImport:
    return parse_import(text.encode(), CSV_MEDIA_TYPE, caps)


def json_parse(document: Any, caps: ImportCaps = CAPS) -> ParsedImport:
    return parse_import(json.dumps(document).encode(), JSON_MEDIA_TYPE, caps)


def json_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "name": "Customer ID",
        "meaning": "The identifier a customer keeps in every system.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": "payments-stewards",
    }
    row.update(overrides)
    return row


def errors_of(parsed: ParsedImport) -> list[tuple[int, str | None, str]]:
    return [(e.row, e.field, e.problem) for e in parsed.errors]


def test_a_csv_with_bom_quotes_and_lists_parses_into_rows() -> None:
    text = (
        "﻿Name, MEANING ,synonyms,examples,logical_type,format,allowed_values,unit,"
        "classification,pii,owner,related_terms\r\n"
        '"Customer ID","The id, as ""issued"",\nkept everywhere.", Client ID | Cust ID |,'
        "C-1|C-2,string,,,,internal,YES,payments-stewards,Account|019b2c4d-7e8f-7a1b-9c2d-"
        "3e4f5a6b7c8d\r\n"
        "\r\n"
        ",,,,,,,,,,,\r\n"
        "Order Total,What an order costs.,,,number,decimal(10;2),,EUR,public,no,"
        "ana@example.com,\r\n"
    )
    parsed = csv_parse(text)
    assert parsed.errors == ()
    assert parsed.row_count == 2
    first, second = (row.data for row in parsed.rows)
    assert [row.row for row in parsed.rows] == [1, 2]
    assert first.name == "Customer ID"
    assert first.meaning == 'The id, as "issued",\nkept everywhere.'
    assert first.synonyms == ("Client ID", "Cust ID")
    assert first.examples == ("C-1", "C-2")
    assert first.pii is True
    assert first.format is None
    assert first.unit is None
    assert first.allowed_values == ()
    assert first.related_terms == ("Account", "019b2c4d-7e8f-7a1b-9c2d-3e4f5a6b7c8d")
    assert second.pii is False
    assert second.format == "decimal(10;2)"
    assert second.unit == "EUR"
    assert second.owner == "ana@example.com"


def test_json_parses_through_the_strict_loader() -> None:
    document = [
        json_row(synonyms=["Client ID"], related_terms=["Account"], format=None, pii=True),
        json_row(name="Order Total", logical_type="number", unit="EUR"),
    ]
    parsed = json_parse(document)
    assert parsed.errors == ()
    assert [row.data.name for row in parsed.rows] == ["Customer ID", "Order Total"]
    assert parsed.rows[0].data.synonyms == ("Client ID",)
    assert parsed.rows[0].data.pii is True
    # BOM tolerated for JSON too.
    bommed = parse_import(b"\xef\xbb\xbf" + json.dumps(document).encode(), JSON_MEDIA_TYPE, CAPS)
    assert bommed.content_sha256 == parsed.content_sha256


@pytest.mark.parametrize(
    ("body", "media_type", "detail"),
    [
        (b'{"name": "x"}', JSON_MEDIA_TYPE, "The JSON file must be an array of term objects."),
        (b'"text"', JSON_MEDIA_TYPE, "The JSON file must be an array of term objects."),
        (b"[{]", JSON_MEDIA_TYPE, "The file is not valid JSON."),
        (b'[{"name": "a", "name": "b"}]', JSON_MEDIA_TYPE, "The file is not valid JSON."),
        (b'[{"pii": NaN}]', JSON_MEDIA_TYPE, "The file is not valid JSON."),
        (
            b"[" * (MAX_NESTING_DEPTH + 1) + b"]" * (MAX_NESTING_DEPTH + 1),
            JSON_MEDIA_TYPE,
            "The file is not valid JSON.",
        ),
        (b"[\xff\xfe]", JSON_MEDIA_TYPE, "The file is not valid UTF-8 text."),
        (HEADER.encode() + b"\n\xc3\x28", CSV_MEDIA_TYPE, "The file is not valid UTF-8 text."),
        (HEADER.encode() + b"\na\x00b", CSV_MEDIA_TYPE, "The file contains a NUL character."),
        (b"", CSV_MEDIA_TYPE, "The file holds no terms."),
        (b"\n\n", CSV_MEDIA_TYPE, "The file holds no terms."),
        (HEADER.encode() + b"\n", CSV_MEDIA_TYPE, "The file holds no terms."),
        (b"[]", JSON_MEDIA_TYPE, "The file holds no terms."),
    ],
)
def test_an_unreadable_file_is_refused_with_a_fixed_text(
    body: bytes, media_type: str, detail: str
) -> None:
    with pytest.raises(ImportUnreadable) as caught:
        parse_import(body, media_type, CAPS)
    assert (caught.value.status, caught.value.slug, caught.value.detail) == (
        422,
        "import-unreadable",
        detail,
    )


def test_header_problems_name_the_column_never_a_cell_value() -> None:
    with pytest.raises(ImportUnreadable) as caught:
        csv_parse(f"{HEADER},{PLANTED}\n")
    detail = str(caught.value.detail)
    assert detail.startswith(f"Column {len(IMPORT_COLUMNS) + 1} has an unknown header.")
    assert PLANTED not in detail

    without_owner = ",".join(c for c in IMPORT_COLUMNS if c != "owner")
    with pytest.raises(ImportUnreadable) as caught:
        csv_parse(f"{without_owner}\n")
    assert caught.value.detail == 'The required column "owner" is missing.'

    with pytest.raises(ImportUnreadable) as caught:
        csv_parse(f"{HEADER},Meaning\n")
    assert caught.value.detail == 'The column "meaning" appears more than once.'

    # Optional columns may be left out, in any order.
    parsed = csv_parse(
        "owner,pii,classification,logical_type,meaning,name\nana,no,public,string,M,Basket\n"
    )
    assert parsed.errors == ()
    assert parsed.rows[0].data.name == "Basket"


def test_the_row_cap_and_the_cell_size_limit() -> None:
    line = "Term {i},Meaning,,,string,,,,public,no,ana,\n"
    text = HEADER + "\n" + "".join(line.format(i=i) for i in range(3))
    assert csv_parse(text, ImportCaps(max_rows=3)).row_count == 3
    with pytest.raises(ImportTooManyRows) as caught:
        csv_parse(text, ImportCaps(max_rows=2))
    assert (caught.value.status, caught.value.slug) == (413, "payload-too-large")
    assert caught.value.detail == "The file holds more than 2 terms. Split it into smaller files."
    rows = [json_row(name=f"T{i}") for i in range(3)]
    caps = ImportCaps(max_rows=2)
    with pytest.raises(ImportTooManyRows):
        json_parse(rows, caps)

    huge = "x" * (FIELD_SIZE_LIMIT + 1)
    with pytest.raises(ImportUnreadable) as unreadable:
        csv_parse(f"{HEADER}\nName,{huge},,,string,,,,public,no,ana,\n")
    assert "is not valid CSV" in str(unreadable.value.detail)
    with pytest.raises(ImportUnreadable):
        csv_parse(f'{HEADER}\n"unclosed,quote\n')


def test_row_errors_use_fixed_texts_and_never_echo_a_value() -> None:
    planted = PLANTED
    document: list[Any] = [
        json_row(name=f"{planted}\t"),  # 1: name rule
        json_row(name="T2", meaning=planted * 200),  # 2: too long
        json_row(name="T3", logical_type=planted),  # 3
        json_row(name="T4", classification=planted, pii=planted),  # 4
        json_row(name="T5", synonyms=[planted, planted]),  # 5: repeated
        json_row(name="T6", examples=[planted] * 11),  # 6: too many
        json_row(name="T7", allowed_values=[planted, planted]),  # 7
        json_row(name="T8", format=planted * 10, unit=planted * 5),  # 8
        json_row(name="T9", owner=planted * 30),  # 9
        json_row(name="T10", related_terms=[planted] * 21),  # 10
        {k: v for k, v in json_row(name="T11").items() if k not in ("meaning", "owner")},  # 11
        json_row(name="T12", **{planted: "x"}),  # 12: unknown key
        planted,  # 13: not an object
        json_row(name="T14", meaning=f"{planted}\u0000"),  # 14: NUL
        json_row(name="---"),  # 15: no letter or digit
        json_row(name="Basket", synonyms=planted),  # 16: a list given as text
        json_row(name="Order"),  # 17: valid
    ]
    parsed = json_parse(document)
    assert errors_of(parsed) == [
        (1, "name", FIELD_PROBLEMS["name"]),
        (2, "meaning", FIELD_PROBLEMS["meaning"]),
        (3, "logical_type", FIELD_PROBLEMS["logical_type"]),
        (4, "classification", FIELD_PROBLEMS["classification"]),
        (4, "pii", FIELD_PROBLEMS["pii"]),
        (5, "synonyms", FIELD_PROBLEMS["synonyms"]),
        (6, "examples", FIELD_PROBLEMS["examples"]),
        (7, "allowed_values", FIELD_PROBLEMS["allowed_values"]),
        (8, "format", FIELD_PROBLEMS["format"]),
        (8, "unit", FIELD_PROBLEMS["unit"]),
        (9, "owner", FIELD_PROBLEMS["owner"]),
        (10, "related_terms", FIELD_PROBLEMS["related_terms"]),
        (11, "meaning", REQUIRED),
        (11, "owner", REQUIRED),
        (12, None, UNKNOWN_FIELD),
        (13, None, ROW_NOT_OBJECT),
        (14, "meaning", NUL_VALUE),
        (15, "name", NAME_NO_LETTER),
        (16, "synonyms", FIELD_PROBLEMS["synonyms"]),
    ]
    assert [row.row for row in parsed.rows] == [17]
    assert parsed.row_count == 17
    assert planted not in json.dumps([e.__dict__ for e in parsed.errors])


def test_csv_row_problems_pii_words_and_extra_cells() -> None:
    text = (
        f"{HEADER}\n"
        f"A,M,,,string,,,,public,{PLANTED},ana,\n"
        "B,M,,,string,,,,public,true,ana,\n"
        f"C,M,,,string,,,,public,no,ana,,{PLANTED}\n"
        "D,M,,,string,,,,public,no,ana,,,\n"
        "E,M,,,string,,,,public\n"
    )
    parsed = csv_parse(text)
    assert errors_of(parsed) == [
        (1, "pii", FIELD_PROBLEMS["pii"]),
        (2, "pii", FIELD_PROBLEMS["pii"]),
        (3, None, "The row has more cells than the header."),
        (5, "pii", REQUIRED),
        (5, "owner", REQUIRED),
    ]
    # Empty trailing cells are not extra cells.
    assert [row.row for row in parsed.rows] == [4]
    assert PLANTED not in json.dumps([e.__dict__ for e in parsed.errors])


def test_two_rows_with_one_normalised_name_are_both_errors() -> None:
    parsed = json_parse(
        [json_row(name="Customer ID"), json_row(name="Order"), json_row(name="customer  id")]
    )
    assert errors_of(parsed) == [(1, "name", DUPLICATE_NAME), (3, "name", DUPLICATE_NAME)]
    assert [row.data.name for row in parsed.rows] == ["Order"]
    # A row with another problem still counts for the duplicate check.
    mixed = json_parse([json_row(name="Refund", logical_type="text"), json_row(name="refund")])
    assert errors_of(mixed) == [
        (1, "name", DUPLICATE_NAME),
        (1, "logical_type", FIELD_PROBLEMS["logical_type"]),
        (2, "name", DUPLICATE_NAME),
    ]
    assert mixed.rows == ()


def test_the_content_hash_follows_the_checked_rows() -> None:
    one = json_parse([json_row(), json_row(name="Order")])
    same = json_parse([json_row(), json_row(name="Order")])
    other = json_parse([json_row(), json_row(name="Order", pii=True)])
    assert one.content_sha256 == same.content_sha256
    assert len(one.content_sha256) == 64
    assert other.content_sha256 != one.content_sha256


def test_media_types() -> None:
    assert media_type_of("text/csv; charset=utf-8") == CSV_MEDIA_TYPE
    assert media_type_of(" Application/JSON ") == JSON_MEDIA_TYPE
    for refused in ("text/plain", "", None, f"application/{PLANTED}"):
        with pytest.raises(ImportMediaTypeRefused) as caught:
            media_type_of(refused)
        assert (caught.value.status, caught.value.slug) == (415, "unsupported-media-type")
        assert PLANTED not in str(caught.value.detail)
    with pytest.raises(ImportMediaTypeRefused):
        parse_import(b"[]", "text/plain", CAPS)


def test_sort_errors_orders_by_row_then_column_and_keeps_one_per_field() -> None:
    errors = [
        RowError(2, "owner", "b"),
        RowError(1, "pii", "a"),
        RowError(1, None, "row"),
        RowError(1, "name", "first"),
        RowError(1, "name", "second"),
    ]
    assert [(e.row, e.field, e.problem) for e in sort_errors(errors)] == [
        (1, None, "row"),
        (1, "name", "first"),
        (1, "pii", "a"),
        (2, "owner", "b"),
    ]


def test_the_import_caps_are_positive_settings() -> None:
    settings = ContractsSettings()
    assert settings.glossary_import_max_bytes == 1048576
    assert settings.glossary_import_max_rows == 500
    for field in ("glossary_import_max_bytes", "glossary_import_max_rows"):
        with pytest.raises(ValidationError):
            ContractsSettings(**{field: 0})


@pytest.mark.parametrize("length", [121, 513, 5000])
def test_a_name_far_over_the_limit_is_a_row_error_not_a_crash(length: int) -> None:
    parsed = json_parse([json_row(name="n" * length)])
    assert parsed.rows == ()
    assert [(error.row, error.field) for error in parsed.errors] == [(1, "name")]
