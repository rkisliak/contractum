"""Bulk import of glossary terms from a CSV or JSON file: parse, check and propose.

**The file.** CSV is UTF-8 (a byte order mark is allowed) with a header row; the columns are
:data:`IMPORT_COLUMNS` in any order, matched without regard to case or surrounding spaces. List
columns (:data:`LIST_COLUMNS`) separate their values with ``|``; ``pii`` is ``yes`` or ``no``.
JSON is an array of objects with the same keys, lists as arrays and ``pii`` as a boolean, read
through ``dc_odcs.loader.load_json`` (duplicate keys, ``NaN`` and deep nesting refused), never
``json.loads``. Rows are numbered from 1 in file order, header and blank lines not counted.

**Untrusted bytes.** The route reads the body with a byte cap before anything here runs; this
module refuses an unsupported media type (415), text that is not strict UTF-8 or holds a NUL,
broken CSV or JSON, a missing, unknown or repeated column (422 ``import-unreadable``), and more
than the row cap (413). A CSV cell is limited by ``csv.field_size_limit``. Every row is a strict
:class:`ImportRow` (unknown keys refused) with the same limits as a proposal through the API.

**Value-free errors.** A row problem is ``{row, field, problem}`` whose ``problem`` is one of the
fixed texts in this module. A submitted value never appears in an error or a refusal: an unknown
column is named by its position, never by its header text.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from dc_auth.authz_wire import MAX_LOOKUP_NAME_LENGTH
from dc_core.problems import ProblemError
from dc_odcs.loader import load_json
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
    field_validator,
)

from dc_contracts.glossary.fields import (
    ALLOWED_VALUE_MAX_CHARS,
    MAX_ALLOWED_VALUES,
    MAX_EXAMPLES,
    MAX_RELATED_TERMS,
    MAX_SYNONYMS,
    TERM_NAME_MAX_CHARS,
    AllowedValue,
    Example,
    FormatText,
    GlossaryClassification,
    GlossaryLogicalType,
    Meaning,
    TermName,
    UnitText,
)
from dc_contracts.glossary.keys import term_key

IMPORT_COLUMNS: tuple[str, ...] = (
    "name",
    "meaning",
    "synonyms",
    "examples",
    "logical_type",
    "format",
    "allowed_values",
    "unit",
    "classification",
    "pii",
    "owner",
    "related_terms",
)
REQUIRED_COLUMNS: tuple[str, ...] = (
    "name",
    "meaning",
    "logical_type",
    "classification",
    "pii",
    "owner",
)
LIST_COLUMNS: tuple[str, ...] = ("synonyms", "examples", "allowed_values", "related_terms")
LIST_SEPARATOR = "|"
CSV_MEDIA_TYPE = "text/csv"
JSON_MEDIA_TYPE = "application/json"
MEDIA_TYPES: tuple[str, ...] = (CSV_MEDIA_TYPE, JSON_MEDIA_TYPE)
# The owner is a username, an e-mail or a group name, as long as identity's lookup accepts.
OWNER_MAX_CHARS = MAX_LOOKUP_NAME_LENGTH
# The widest legal cell is the allowed-values list (100 values of 200 characters and the
# separators); anything longer cannot be a valid cell, so the CSV reader stops at it.
FIELD_SIZE_LIMIT = MAX_ALLOWED_VALUES * (ALLOWED_VALUE_MAX_CHARS + 1) + 1024
_PII_WORDS = {"yes": True, "no": False}

# ---- fixed texts (never a submitted value) ---------------------------------------------------

REQUIRED = "This field is required."
UNKNOWN_FIELD = "The row has a field that is not an import column."
EXTRA_CELLS = "The row has more cells than the header."
ROW_NOT_OBJECT = "Each row must be a JSON object."
NUL_VALUE = "The value contains a NUL character."
NAME_NO_LETTER = "The name must contain a letter or a number."
DUPLICATE_NAME = "Duplicate name in this file."
NAME_TAKEN = (
    "An approved term you can see in this folder chain already uses this name or one of these "
    "synonyms."
)
OWNER_UNKNOWN = "No single active user or group has this name."
FIELD_PROBLEMS: Mapping[str, str] = {
    "name": (
        "Use 1 to 120 characters: letters, numbers, spaces and - _ . , ( ) & ' / : # + @ only."
    ),
    "meaning": "Use 1 to 2000 characters.",
    "synonyms": (
        "Use at most 20 synonyms, each used once, of 1 to 120 characters: letters, numbers, "
        "spaces and - _ . , ( ) & ' / : # + @ only."
    ),
    "examples": "Use at most 10 examples of 1 to 200 characters each.",
    "logical_type": (
        "Use one of: string, integer, number, boolean, date, timestamp, time, object, array."
    ),
    "format": "Use at most 64 characters.",
    "allowed_values": "Use at most 100 allowed values, each used once, of 1 to 200 characters.",
    "unit": "Use at most 32 characters.",
    "classification": "Use one of: public, internal, confidential, restricted.",
    "pii": "Use yes or no in a CSV file, true or false in a JSON file.",
    "owner": "Use a username, an e-mail address or a group name of at most 254 characters.",
    "related_terms": (
        "Use at most 20 related terms, each used once: the name or the id of an approved term."
    ),
}

NOT_UTF8 = "The file is not valid UTF-8 text."
NUL_IN_FILE = "The file contains a NUL character."
NO_TERMS = "The file holds no terms."
CSV_BROKEN = f"The file is not valid CSV, or a cell holds more than {FIELD_SIZE_LIMIT} characters."
JSON_BROKEN = "The file is not valid JSON."
JSON_NOT_ARRAY = "The JSON file must be an array of term objects."
MEDIA_TYPE_REFUSED = f"Send the file as {CSV_MEDIA_TYPE} or {JSON_MEDIA_TYPE}."


class ImportUnreadable(ProblemError):
    """422 ``import-unreadable``: the file cannot be read as an import at all."""

    def __init__(self, detail: str) -> None:
        super().__init__(422, "import-unreadable", "Unprocessable Content", detail)


class ImportTooManyRows(ProblemError):
    """413 ``payload-too-large``: more terms than ``DC_GLOSSARY_IMPORT_MAX_ROWS``."""

    def __init__(self, max_rows: int) -> None:
        super().__init__(
            413,
            "payload-too-large",
            "Payload Too Large",
            f"The file holds more than {max_rows} terms. Split it into smaller files.",
        )


class ImportMediaTypeRefused(ProblemError):
    """415 ``unsupported-media-type``: the body is neither CSV nor JSON (never echoed)."""

    def __init__(self) -> None:
        super().__init__(
            415, "unsupported-media-type", "Unsupported Media Type", MEDIA_TYPE_REFUSED
        )


# ---- the row model ---------------------------------------------------------------------------

OwnerName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=OWNER_MAX_CHARS)
]
RelatedRef = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=TERM_NAME_MAX_CHARS)
]


class ImportRow(BaseModel):
    """One term of an import file, with the limits of a proposal through the API.

    ``owner`` is a name that identity resolves; ``related_terms`` holds names or ids of approved
    terms, resolved by the import check.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: TermName
    meaning: Meaning
    synonyms: tuple[TermName, ...] = Field(default=(), max_length=MAX_SYNONYMS)
    examples: tuple[Example, ...] = Field(default=(), max_length=MAX_EXAMPLES)
    logical_type: GlossaryLogicalType
    format: FormatText | None = None
    allowed_values: tuple[AllowedValue, ...] = Field(default=(), max_length=MAX_ALLOWED_VALUES)
    unit: UnitText | None = None
    classification: GlossaryClassification
    pii: StrictBool
    owner: OwnerName
    related_terms: tuple[RelatedRef, ...] = Field(default=(), max_length=MAX_RELATED_TERMS)

    @field_validator("synonyms", "allowed_values", "related_terms")
    @classmethod
    def _no_repeats(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(values)) != len(values):
            raise ValueError("must not repeat a value")
        return values


@dataclass(frozen=True)
class ImportCaps:
    """The two import limits (``DC_GLOSSARY_IMPORT_MAX_BYTES`` is applied before parsing)."""

    max_rows: int


@dataclass(frozen=True)
class RowError:
    """One problem of one row: ``field`` is an import column, or None for the whole row."""

    row: int
    field: str | None
    problem: str


@dataclass(frozen=True)
class ParsedRow:
    row: int
    data: ImportRow


@dataclass(frozen=True)
class ParsedImport:
    """The rows that passed the row checks, every row problem, and the row count."""

    rows: tuple[ParsedRow, ...]
    errors: tuple[RowError, ...]
    row_count: int

    @property
    def content_sha256(self) -> str:
        """SHA-256 of the canonical JSON of the checked rows, in file order."""
        canonical = [row.data.model_dump(mode="json") for row in self.rows]
        encoded = json.dumps(
            canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        return hashlib.sha256(encoded).hexdigest()


def sort_errors(errors: Sequence[RowError]) -> tuple[RowError, ...]:
    """Row order, then column order (a whole-row problem first); one problem per row and field."""
    order = {name: index for index, name in enumerate(IMPORT_COLUMNS)}
    unique: dict[tuple[int, str | None], RowError] = {}
    for error in errors:
        unique.setdefault((error.row, error.field), error)
    return tuple(
        sorted(
            unique.values(),
            key=lambda e: (e.row, -1 if e.field is None else order.get(e.field, len(order))),
        )
    )


# ---- parsing ---------------------------------------------------------------------------------


def media_type_of(content_type: str | None) -> str:
    """The supported media type of a ``Content-Type`` header (parameters ignored), else 415."""
    normalised = (content_type or "").split(";", 1)[0].strip().lower()
    if normalised not in MEDIA_TYPES:
        raise ImportMediaTypeRefused()
    return normalised


def _decode(body: bytes) -> str:
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImportUnreadable(NOT_UTF8) from exc
    if "\x00" in text:
        raise ImportUnreadable(NUL_IN_FILE)
    return text


def _header(cells: Sequence[str]) -> list[str]:
    columns = [cell.strip().lower() for cell in cells]
    for position, column in enumerate(columns, start=1):
        if column not in IMPORT_COLUMNS:
            raise ImportUnreadable(
                f"Column {position} has an unknown header. Use only: {', '.join(IMPORT_COLUMNS)}."
            )
    for column in IMPORT_COLUMNS:
        if columns.count(column) > 1:
            raise ImportUnreadable(f'The column "{column}" appears more than once.')
    for column in REQUIRED_COLUMNS:
        if column not in columns:
            raise ImportUnreadable(f'The required column "{column}" is missing.')
    return columns


def _csv_value(column: str, cell: str) -> object:
    if column in LIST_COLUMNS:
        return [part.strip() for part in cell.split(LIST_SEPARATOR) if part.strip()]
    if column == "pii":
        return _PII_WORDS.get(cell.lower(), cell)
    return cell


def _csv_records(text: str) -> Iterator[tuple[dict[str, object], bool]]:
    """``(record, extra_cells)`` per non-blank data row; raises ``ImportUnreadable``."""
    csv.field_size_limit(FIELD_SIZE_LIMIT)
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header: list[str] | None = None
        for cells in reader:
            stripped = [cell.strip() for cell in cells]
            if not any(stripped):
                continue
            if header is None:
                header = _header(stripped)
                continue
            record = {
                column: _csv_value(column, cell)
                for column, cell in zip(header, stripped, strict=False)
                if cell
            }
            yield record, any(stripped[len(header) :])
    except csv.Error as exc:
        raise ImportUnreadable(CSV_BROKEN) from exc
    if header is None:
        raise ImportUnreadable(NO_TERMS)


def _json_records(text: str) -> list[object]:
    try:
        document = load_json(text)
    except ValueError as exc:  # JSONDecodeError, duplicate keys, NaN, nesting too deep
        raise ImportUnreadable(JSON_BROKEN) from exc
    if not isinstance(document, list):
        raise ImportUnreadable(JSON_NOT_ARRAY)
    return document


def _json_record(item: dict[str, Any]) -> dict[str, object]:
    """A JSON row: ``null`` means absent, like an empty CSV cell."""
    return {key: value for key, value in item.items() if value is not None}


def _has_nul(value: object) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, list):
        return any(isinstance(item, str) and "\x00" in item for item in value)
    return False


def _check_record(
    row: int, record: Mapping[str, object]
) -> tuple[ImportRow | None, list[RowError]]:
    """Validate one record against :class:`ImportRow`, mapping each problem to a fixed text."""
    errors = [
        RowError(row, key, NUL_VALUE)
        for key, value in record.items()
        if key in IMPORT_COLUMNS and _has_nul(value)
    ]
    refused = {error.field for error in errors}
    data = {key: value for key, value in record.items() if key not in refused}
    try:
        parsed = ImportRow.model_validate(data)
    except ValidationError as exc:
        for problem in exc.errors():
            loc = problem["loc"]
            column = loc[0] if loc and loc[0] in IMPORT_COLUMNS else None
            if problem["type"] == "extra_forbidden" or column is None:
                errors.append(RowError(row, None, UNKNOWN_FIELD))
            elif column in refused:
                continue
            elif problem["type"] == "missing":
                errors.append(RowError(row, str(column), REQUIRED))
            else:
                errors.append(RowError(row, str(column), FIELD_PROBLEMS[str(column)]))
        return None, errors
    if errors:
        return None, errors
    return parsed, []


def _records(text: str, media_type: str, caps: ImportCaps) -> Iterator[tuple[int, object, bool]]:
    """``(row number, record, extra_cells)`` in file order, stopping above the row cap."""
    source: Iterator[tuple[object, bool]]
    if media_type == CSV_MEDIA_TYPE:
        source = iter(_csv_records(text))
    else:
        source = ((item, False) for item in _json_records(text))
    for row, (record, extra) in enumerate(source, start=1):
        if row > caps.max_rows:
            raise ImportTooManyRows(caps.max_rows)
        yield row, record, extra


def parse_import(body: bytes, media_type: str, caps: ImportCaps) -> ParsedImport:
    """Read an import file into checked rows and value-free row problems.

    ``media_type`` comes from :func:`media_type_of`. Raises ``ImportUnreadable``,
    ``ImportTooManyRows`` or ``ImportMediaTypeRefused``; a row problem never raises.
    """
    if media_type not in MEDIA_TYPES:
        raise ImportMediaTypeRefused()
    text = _decode(body)
    rows: list[ParsedRow] = []
    errors: list[RowError] = []
    row_count = 0
    for row, record, extra in _records(text, media_type, caps):
        row_count = row
        if not isinstance(record, dict):
            errors.append(RowError(row, None, ROW_NOT_OBJECT))
            continue
        checked, problems = _check_record(
            row, record if media_type == CSV_MEDIA_TYPE else _json_record(record)
        )
        if extra:
            problems.append(RowError(row, None, EXTRA_CELLS))
        errors.extend(problems)
        if checked is not None and not extra:
            rows.append(ParsedRow(row, checked))
    if row_count == 0:
        raise ImportUnreadable(NO_TERMS)
    rows, name_errors = _check_names(rows)
    errors.extend(name_errors)
    return ParsedImport(rows=tuple(rows), errors=sort_errors(errors), row_count=row_count)


def _check_names(rows: Sequence[ParsedRow]) -> tuple[list[ParsedRow], list[RowError]]:
    """A name needs a letter or digit, and two rows of one file never share a normalised name."""
    errors: list[RowError] = []
    by_key: defaultdict[str, list[ParsedRow]] = defaultdict(list)
    for parsed in rows:
        key = term_key(parsed.data.name)
        if not key:
            errors.append(RowError(parsed.row, "name", NAME_NO_LETTER))
        else:
            by_key[key].append(parsed)
    duplicated = {p.row for group in by_key.values() if len(group) > 1 for p in group}
    errors.extend(RowError(row, "name", DUPLICATE_NAME) for row in sorted(duplicated))
    refused = {error.row for error in errors}
    return [parsed for parsed in rows if parsed.row not in refused], errors


__all__ = [
    "CSV_MEDIA_TYPE",
    "FIELD_PROBLEMS",
    "FIELD_SIZE_LIMIT",
    "IMPORT_COLUMNS",
    "JSON_MEDIA_TYPE",
    "LIST_COLUMNS",
    "MEDIA_TYPES",
    "REQUIRED_COLUMNS",
    "ImportCaps",
    "ImportMediaTypeRefused",
    "ImportRow",
    "ImportTooManyRows",
    "ImportUnreadable",
    "ParsedImport",
    "ParsedRow",
    "RowError",
    "media_type_of",
    "parse_import",
    "sort_errors",
]
