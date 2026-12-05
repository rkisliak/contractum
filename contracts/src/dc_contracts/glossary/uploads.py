"""Candidate sources: a column inventory a steward uploads so detection sees more columns.

**The file.** One of three shapes, all read as untrusted input:

* a ``contractum-catalog`` version 1 JSON file, as ``contractum catalog export`` writes it:
  ``format``, ``version``, ``generated_at``, ``source.adapter`` and
  ``tables[{schema, name, columns[{name, type, nullable, comment}]}]``;
* a JSON array of ``{table, column, type, nullable, comment}`` objects (``table``, ``nullable``
  and ``comment`` optional);
* CSV with a header row naming the same columns (case and surrounding spaces ignored; ``column``
  and ``type`` required). ``nullable`` is ``true``/``false`` or ``yes``/``no``.

Every model refuses unknown keys (``extra="forbid"``), so no value, sample or statistics field
can ride along. Rows are numbered from 1 in file order (the header and blank CSV lines are not
counted; in a catalog file, every column of every table is a row).

**What is kept.** Only the table (schema-qualified for a catalog file), the column name, its
normalised key, its type family and the physical type text. Nullability and comments are read
and bounded, then dropped.

**Formula safety.** After NFKC normalisation, a table, column or type cell that starts with
``=``, ``+``, ``-``, ``@``, a tab or a carriage return (after leading spaces), or holds any
control character, is a row error and is never stored, so an exported list cannot carry a
spreadsheet formula. Comments are never stored, so they are only bounded.

**Caps.** The route caps the bytes (``DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_BYTES``) before anything
here runs; more rows than ``DC_GLOSSARY_CANDIDATE_UPLOAD_MAX_ROWS`` or more than
:data:`MAX_TABLES` tables is 413. Errors are value-free: ``{row, field, problem}`` with the fixed
texts of this module.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from dc_auth.authorizer import FolderFacts
from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork
from dc_odcs.terms import match_key
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError
from sqlalchemy import delete, insert, or_

from dc_contracts.glossary.candidates import mark_dirty, type_family
from dc_contracts.glossary.events import CANDIDATE_SOURCE_AGGREGATE, CANDIDATE_SOURCE_UPLOADED
from dc_contracts.glossary.models import GlossaryCandidateEvidence, GlossaryCandidateUpload
from dc_contracts.glossary.upload_io import (
    CSV_MEDIA_TYPE,
    MEDIA_TYPES,
    ImportMediaTypeRefused,
    ImportUnreadable,
    RowError,
    csv_rows,
    decode_text,
    load_json_document,
    sort_errors,
)

CATALOG_FORMAT = "contractum-catalog"
CATALOG_VERSION = 1
UPLOAD_COLUMNS: tuple[str, ...] = ("table", "column", "type", "nullable", "comment")
REQUIRED_COLUMNS: tuple[str, ...] = ("column", "type")
MAX_TABLES = 1000
MAX_TABLE_CHARS = 256
MAX_COLUMN_CHARS = 128
MAX_TYPE_CHARS = 128
MAX_COMMENT_CHARS = 1000
MAX_META_CHARS = 128
_NULLABLE_WORDS = {"true": True, "false": False, "yes": True, "no": False}
_FORMULA_STARTS = frozenset("=+-@\t\r")
_CONTROL_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})

# ---- fixed texts (never a submitted value) ---------------------------------------------------

REQUIRED = "This field is required."
NOT_TEXT = "Use text."
FORMULA_START = (
    "The value must not start with =, +, -, @, a tab or a carriage return (spreadsheet formula)."
)
CONTROL_CHARACTER = "The value must not contain a control character."
DUPLICATE_COLUMN = "Duplicate table and column in this file."
NAME_NO_LETTER = "The column name must contain a letter or a number."
NULLABLE_INVALID = "Use true or false, or yes or no in a CSV file."
UNKNOWN_FIELD = "The row has a field that is not an upload column."
ROW_NOT_OBJECT = "Each row must be a JSON object."
EXTRA_CELLS = "The row has more cells than the header."
TOO_LONG: Mapping[str, str] = {
    "table": f"Use at most {MAX_TABLE_CHARS} characters for the table, schema included.",
    "column": f"Use at most {MAX_COLUMN_CHARS} characters.",
    "type": f"Use at most {MAX_TYPE_CHARS} characters.",
    "comment": f"Use at most {MAX_COMMENT_CHARS} characters.",
}

NO_COLUMNS = "The file holds no columns."
CSV_BROKEN = "The file is not valid CSV, or a cell is far too long."
NOT_A_SOURCE = "The JSON file must be a contractum-catalog file or an array of column objects."
CATALOG_INVALID = (
    "The file does not follow the contractum-catalog version 1 format: check format, version, "
    "generated_at, source and tables, and that no other field is present."
)


class UploadTooLarge(ProblemError):
    """413 ``payload-too-large``: more rows or tables than the caps allow."""

    def __init__(self, detail: str) -> None:
        super().__init__(413, "payload-too-large", "Payload Too Large", detail)


def _too_many_rows(max_rows: int) -> UploadTooLarge:
    return UploadTooLarge(
        f"The file holds more than {max_rows} columns. Split it into smaller files."
    )


def _too_many_tables() -> UploadTooLarge:
    return UploadTooLarge(
        f"The file holds more than {MAX_TABLES} tables. Split it into smaller files."
    )


# ---- models ----------------------------------------------------------------------------------


class CatalogColumnIn(BaseModel):
    """One column of a catalog file: a name, a type text, nullability and a comment, no value."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: StrictStr
    type: StrictStr
    nullable: StrictBool | None = None
    comment: StrictStr | None = None


class CatalogTableIn(BaseModel):
    """One table of a catalog file; its columns are checked one by one (row errors)."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_name: StrictStr | None = Field(default=None, alias="schema")
    name: StrictStr
    columns: list[Any]


class CatalogSourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    adapter: StrictStr = Field(min_length=1, max_length=MAX_META_CHARS)


class CatalogDocumentIn(BaseModel):
    """The ``contractum-catalog`` version 1 document; any other top-level key is refused."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal["contractum-catalog"]
    version: Literal[1]
    generated_at: StrictStr = Field(min_length=1, max_length=MAX_META_CHARS)
    source: CatalogSourceIn
    tables: list[CatalogTableIn]


class UploadRowIn(BaseModel):
    """One row of a plain JSON array or a CSV file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    table: StrictStr | None = None
    column: StrictStr
    type: StrictStr
    nullable: StrictBool | None = None
    comment: StrictStr | None = None


# ---- results ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class UploadCaps:
    """The row cap (the byte cap is applied by the route before parsing)."""

    max_rows: int


@dataclass(frozen=True)
class SourceColumn:
    """One column that passed every check: exactly what is stored."""

    row: int
    table: str | None
    column: str
    key: str
    type_family: str
    physical_type: str


@dataclass(frozen=True)
class ParsedSource:
    """The columns ready to store, every row problem and the row count."""

    columns: tuple[SourceColumn, ...]
    errors: tuple[RowError, ...]
    row_count: int

    @property
    def ready(self) -> int:
        return len(self.columns)

    @property
    def content_sha256(self) -> str:
        """SHA-256 of the canonical JSON of the kept (table, column, type) rows, in file order."""
        canonical = [[c.table, c.column, c.physical_type] for c in self.columns]
        encoded = json.dumps(canonical, separators=(",", ":"), ensure_ascii=False).encode()
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class _Raw:
    """One row before the text checks: values as read, ``None`` when absent."""

    row: int
    table: object
    column: object
    type: object
    nullable: object
    comment: object


# ---- cell checks -----------------------------------------------------------------------------


def _clean(value: object) -> tuple[str | None, str | None]:
    """``(text, problem)``: the NFKC text without surrounding spaces, or the fixed problem."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, NOT_TEXT
    text = unicodedata.normalize("NFKC", value).strip(" ")
    if text and text[0] in _FORMULA_STARTS:
        return None, FORMULA_START
    if any(unicodedata.category(char) in _CONTROL_CATEGORIES for char in text):
        return None, CONTROL_CHARACTER
    return (text or None), None


def _checked_text(field: str, value: object, limit: int) -> tuple[str | None, str | None]:
    """The cleaned text of one column of a row and its problem, if any."""
    text, problem = _clean(value)
    if problem is None and text is None and field in REQUIRED_COLUMNS:
        problem = REQUIRED
    if problem is None and text is not None and len(text) > limit:
        problem = TOO_LONG[field]
    return text, problem


def _extra_errors(raw: _Raw) -> list[RowError]:
    """The problems of the optional ``nullable`` and ``comment`` values."""
    errors: list[RowError] = []
    if raw.nullable is not None and not isinstance(raw.nullable, bool):
        errors.append(RowError(raw.row, "nullable", NULLABLE_INVALID))
    if raw.comment is None:
        return errors
    if not isinstance(raw.comment, str):
        errors.append(RowError(raw.row, "comment", NOT_TEXT))
    elif len(raw.comment) > MAX_COMMENT_CHARS:
        errors.append(RowError(raw.row, "comment", TOO_LONG["comment"]))
    return errors


def _check_raw(raw: _Raw) -> tuple[SourceColumn | None, list[RowError]]:
    errors: list[RowError] = []
    texts: dict[str, str | None] = {}
    for field, value, limit in (
        ("table", raw.table, MAX_TABLE_CHARS),
        ("column", raw.column, MAX_COLUMN_CHARS),
        ("type", raw.type, MAX_TYPE_CHARS),
    ):
        texts[field], problem = _checked_text(field, value, limit)
        if problem is not None:
            errors.append(RowError(raw.row, field, problem))
    errors.extend(_extra_errors(raw))
    column, physical = texts["column"], texts["type"]
    key = ""
    if column is not None and not any(e.field == "column" for e in errors):
        key = match_key(column)
        if not key:
            errors.append(RowError(raw.row, "column", NAME_NO_LETTER))
    if errors or column is None or physical is None:
        return None, errors
    return (
        SourceColumn(
            row=raw.row,
            table=texts["table"],
            column=column,
            key=key,
            type_family=type_family(None, physical),
            physical_type=physical,
        ),
        [],
    )


def _validation_errors(row: int, exc: ValidationError, names: Mapping[str, str]) -> list[RowError]:
    """Map a model's problems to fixed texts; ``names`` renames model fields to file columns."""
    errors: list[RowError] = []
    for problem in exc.errors():
        loc = problem["loc"]
        field = names.get(str(loc[0])) if loc else None
        if problem["type"] == "extra_forbidden" or field is None:
            errors.append(RowError(row, None, UNKNOWN_FIELD))
        elif problem["type"] == "missing":
            errors.append(RowError(row, field, REQUIRED))
        elif field == "nullable":
            errors.append(RowError(row, field, NULLABLE_INVALID))
        else:
            errors.append(RowError(row, field, NOT_TEXT))
    return errors


_PLAIN_NAMES = {name: name for name in UPLOAD_COLUMNS}
_CATALOG_NAMES = {
    "name": "column",
    "type": "type",
    "nullable": "nullable",
    "comment": "comment",
}


# ---- readers ---------------------------------------------------------------------------------


def _header(cells: Sequence[str]) -> list[str]:
    columns = [cell.strip().lower() for cell in cells]
    for position, column in enumerate(columns, start=1):
        if column not in UPLOAD_COLUMNS:
            raise ImportUnreadable(
                f"Column {position} has an unknown header. Use only: {', '.join(UPLOAD_COLUMNS)}."
            )
    for column in UPLOAD_COLUMNS:
        if columns.count(column) > 1:
            raise ImportUnreadable(f'The column "{column}" appears more than once.')
    for column in REQUIRED_COLUMNS:
        if column not in columns:
            raise ImportUnreadable(f'The required column "{column}" is missing.')
    return columns


def _csv_items(text: str) -> Iterator[tuple[_Raw | None, list[RowError]]]:
    header: list[str] | None = None
    row = 0
    for cells in csv_rows(text, broken_detail=CSV_BROKEN):
        if header is None:
            header = _header(cells)
            continue
        row += 1
        record: dict[str, object] = {
            column: cell for column, cell in zip(header, cells, strict=False) if cell.strip(" ")
        }
        extra = (
            [RowError(row, None, EXTRA_CELLS)]
            if any(c.strip() for c in cells[len(header) :])
            else []
        )
        nullable = record.get("nullable")
        if isinstance(nullable, str):
            record["nullable"] = _NULLABLE_WORDS.get(nullable.strip().lower(), nullable)
        yield _raw(row, record), extra
    if header is None:
        raise ImportUnreadable(NO_COLUMNS)


def _raw(row: int, record: Mapping[str, object]) -> _Raw:
    return _Raw(
        row=row,
        table=record.get("table"),
        column=record.get("column"),
        type=record.get("type"),
        nullable=record.get("nullable"),
        comment=record.get("comment"),
    )


def _plain_items(items: list[object]) -> Iterator[tuple[_Raw | None, list[RowError]]]:
    for row, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            yield None, [RowError(row, None, ROW_NOT_OBJECT)]
            continue
        record = {key: value for key, value in item.items() if value is not None}
        try:
            UploadRowIn.model_validate(record)
        except ValidationError as exc:
            yield None, _validation_errors(row, exc, _PLAIN_NAMES)
            continue
        yield _raw(row, record), []


def _catalog_document(document: dict[str, Any]) -> CatalogDocumentIn:
    tables = document.get("tables")
    if isinstance(tables, list) and len(tables) > MAX_TABLES:
        raise _too_many_tables()
    try:
        return CatalogDocumentIn.model_validate(document)
    except ValidationError as exc:
        raise ImportUnreadable(CATALOG_INVALID) from exc


def _catalog_table(schema_name: object, table_name: object) -> tuple[str | None, str | None]:
    """The qualified name of one catalog table and its problem, if any."""
    schema, schema_problem = _clean(schema_name)
    name, name_problem = _clean(table_name)
    problem = schema_problem or name_problem or (REQUIRED if name is None else None)
    qualified = f"{schema}.{name}" if schema and name else name
    if problem is None and qualified is not None and len(qualified) > MAX_TABLE_CHARS:
        problem = TOO_LONG["table"]
    return qualified, problem


def _catalog_item(
    row: int, item: object, qualified: str | None, table_problem: str | None
) -> tuple[_Raw | None, list[RowError]]:
    """One column entry of a catalog table, as a raw row with its problems."""
    if not isinstance(item, dict):
        return None, [RowError(row, None, ROW_NOT_OBJECT)]
    record = {key: value for key, value in item.items() if value is not None}
    try:
        column = CatalogColumnIn.model_validate(record)
    except ValidationError as exc:
        return None, _validation_errors(row, exc, _CATALOG_NAMES)
    table_errors = [RowError(row, "table", table_problem)] if table_problem else []
    raw = _Raw(
        row=row,
        table=qualified if not table_problem else None,
        column=column.name,
        type=column.type,
        nullable=column.nullable,
        comment=column.comment,
    )
    return raw, table_errors


def _catalog_items(catalog: CatalogDocumentIn) -> Iterator[tuple[_Raw | None, list[RowError]]]:
    row = 0
    for table in catalog.tables:
        qualified, table_problem = _catalog_table(table.schema_name, table.name)
        for item in table.columns:
            row += 1
            yield _catalog_item(row, item, qualified, table_problem)


def _items(text: str, media_type: str) -> Iterator[tuple[_Raw | None, list[RowError]]]:
    if media_type == CSV_MEDIA_TYPE:
        return _csv_items(text)
    document = load_json_document(text)
    if isinstance(document, list):
        return _plain_items(document)
    if isinstance(document, dict):
        return _catalog_items(_catalog_document(document))
    raise ImportUnreadable(NOT_A_SOURCE)


def _note_position(
    raw: _Raw, seen: defaultdict[tuple[str, str], list[int]], tables: set[str | None]
) -> None:
    """Record where a row sits, for the duplicate check and the table cap."""
    table, _ = _clean(raw.table)
    column, column_problem = _clean(raw.column)
    if column is not None and column_problem is None:
        seen[(table or "", column)].append(raw.row)
    tables.add(table)
    if len(tables) > MAX_TABLES:
        raise _too_many_tables()


def parse_candidate_source(body: bytes, media_type: str, caps: UploadCaps) -> ParsedSource:
    """Read a candidate source into checked columns and value-free row problems (pure).

    ``media_type`` comes from ``upload_io.media_type_of``. Raises ``ImportUnreadable``,
    ``UploadTooLarge`` or ``ImportMediaTypeRefused``; a row problem never raises.
    """
    if media_type not in MEDIA_TYPES:
        raise ImportMediaTypeRefused()
    text = decode_text(body)
    columns: list[SourceColumn] = []
    errors: list[RowError] = []
    seen: defaultdict[tuple[str, str], list[int]] = defaultdict(list)
    tables: set[str | None] = set()
    row_count = 0
    for raw, problems in _items(text, media_type):
        row_count += 1
        if row_count > caps.max_rows:
            raise _too_many_rows(caps.max_rows)
        checked, row_errors = (None, []) if raw is None else _check_raw(raw)
        errors.extend(problems)
        errors.extend(row_errors)
        if raw is not None:
            _note_position(raw, seen, tables)
        if checked is not None and not problems:
            columns.append(checked)
    if row_count == 0:
        raise ImportUnreadable(NO_COLUMNS)
    duplicated = sorted({row for rows in seen.values() if len(rows) > 1 for row in rows})
    errors.extend(RowError(row, "column", DUPLICATE_COLUMN) for row in duplicated)
    refused = {error.row for error in errors}
    return ParsedSource(
        columns=tuple(c for c in columns if c.row not in refused),
        errors=sort_errors(errors, UPLOAD_COLUMNS),
        row_count=row_count,
    )


# ---- storing ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class UploadResult:
    upload_id: uuid.UUID
    added: int
    replaced: int


def partition_of(facts: FolderFacts) -> uuid.UUID:
    """The candidate partition of a folder: its Organization, or the ROOT folder itself."""
    return facts.organization_id if facts.organization_id is not None else facts.id


async def apply_candidate_source(
    uow: UnitOfWork, facts: FolderFacts, parsed: ParsedSource, *, actor_id: str
) -> UploadResult:
    """Store one upload and its evidence in the caller's unit of work; one metadata-only event.

    The caller refused a source with any row error. A newer upload replaces the older upload
    evidence of the same (folder, table); the partition is marked dirty so the next detector pass
    clusters it. The event carries ids, counts and the content hash, never a name or a type.
    """
    session = uow.session
    partition = partition_of(facts)
    upload = GlossaryCandidateUpload(
        folder_id=facts.id,
        partition_folder_id=partition,
        uploaded_by=actor_id,
        content_sha256=parsed.content_sha256,
        rows=parsed.row_count,
    )
    session.add(upload)
    await session.flush()
    tables = {column.table for column in parsed.columns}
    named = sorted(table for table in tables if table is not None)
    same_table = [GlossaryCandidateEvidence.table_name.in_(named)] if named else []
    if None in tables:
        same_table.append(GlossaryCandidateEvidence.table_name.is_(None))
    replaced = 0
    if same_table:
        result = await session.execute(
            delete(GlossaryCandidateEvidence)
            .where(
                GlossaryCandidateEvidence.source == "upload",
                GlossaryCandidateEvidence.folder_id == facts.id,
                GlossaryCandidateEvidence.upload_id != upload.id,
                or_(*same_table),
            )
            .returning(GlossaryCandidateEvidence.id)
        )
        replaced = len(result.all())
    if parsed.columns:
        await session.execute(
            insert(GlossaryCandidateEvidence),
            [
                {
                    "partition_folder_id": partition,
                    "key": column.key,
                    "type_family": column.type_family,
                    "source": "upload",
                    "folder_id": facts.id,
                    "folder_ancestor_ids": list(facts.ancestor_ids),
                    "upload_id": upload.id,
                    "table_name": column.table,
                    "column_name": column.column,
                    "physical_type": column.physical_type,
                }
                for column in parsed.columns
            ],
        )
    await mark_dirty(session, [partition])
    uow.audit(
        CANDIDATE_SOURCE_UPLOADED,
        CANDIDATE_SOURCE_AGGREGATE,
        upload.id,
        before=None,
        after={
            **UnitOfWork.snapshot(upload),
            "added": len(parsed.columns),
            "replaced": replaced,
            "tables": len(tables),
        },
        scope_path=facts.ancestor_ids,
    )
    return UploadResult(upload_id=upload.id, added=len(parsed.columns), replaced=replaced)


__all__ = [
    "CATALOG_FORMAT",
    "CATALOG_INVALID",
    "CATALOG_VERSION",
    "CONTROL_CHARACTER",
    "DUPLICATE_COLUMN",
    "EXTRA_CELLS",
    "FORMULA_START",
    "MAX_COLUMN_CHARS",
    "MAX_COMMENT_CHARS",
    "MAX_TABLES",
    "MAX_TABLE_CHARS",
    "MAX_TYPE_CHARS",
    "NAME_NO_LETTER",
    "NOT_A_SOURCE",
    "NOT_TEXT",
    "NO_COLUMNS",
    "NULLABLE_INVALID",
    "REQUIRED",
    "REQUIRED_COLUMNS",
    "ROW_NOT_OBJECT",
    "TOO_LONG",
    "UNKNOWN_FIELD",
    "UPLOAD_COLUMNS",
    "CatalogColumnIn",
    "CatalogDocumentIn",
    "CatalogSourceIn",
    "CatalogTableIn",
    "ParsedSource",
    "SourceColumn",
    "UploadCaps",
    "UploadResult",
    "UploadRowIn",
    "UploadTooLarge",
    "apply_candidate_source",
    "parse_candidate_source",
    "partition_of",
]
