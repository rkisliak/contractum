"""Reading an uploaded CSV or JSON file: media type, strict UTF-8, CSV rows and row errors.

Shared by the term import (``glossary.importer``) and the candidate source upload
(``glossary.uploads``), so both refuse the same files in the same words.

**Untrusted bytes.** The route reads the body with a byte cap first. :func:`media_type_of`
refuses anything but ``text/csv`` and ``application/json`` (415, never echoing the header);
:func:`decode_text` refuses text that is not strict UTF-8 (a byte order mark is allowed) or holds
a NUL (422 ``import-unreadable``); :func:`csv_rows` reads with the stdlib ``csv`` module in strict
mode and the one process-wide cell limit :data:`CSV_FIELD_SIZE_LIMIT`; JSON is read through
``dc_odcs.loader.load_json`` only (duplicate keys, ``NaN`` and deep nesting refused).

**Value-free errors.** A row problem is a :class:`RowError` ``{row, field, problem}`` whose
``problem`` is a fixed text of the calling module. A submitted value never appears in an error.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from dc_core.problems import ProblemError
from dc_odcs.loader import load_json

from dc_contracts.glossary.fields import ALLOWED_VALUE_MAX_CHARS, MAX_ALLOWED_VALUES

CSV_MEDIA_TYPE = "text/csv"
JSON_MEDIA_TYPE = "application/json"
MEDIA_TYPES: tuple[str, ...] = (CSV_MEDIA_TYPE, JSON_MEDIA_TYPE)
# ``csv.field_size_limit`` is process-wide, so every upload reader uses this one value: the widest
# legal import cell (100 allowed values of 200 characters and the separators) plus a margin. A
# reader with shorter cells checks their length itself.
CSV_FIELD_SIZE_LIMIT = MAX_ALLOWED_VALUES * (ALLOWED_VALUE_MAX_CHARS + 1) + 1024

NOT_UTF8 = "The file is not valid UTF-8 text."
NUL_IN_FILE = "The file contains a NUL character."
JSON_BROKEN = "The file is not valid JSON."
MEDIA_TYPE_REFUSED = f"Send the file as {CSV_MEDIA_TYPE} or {JSON_MEDIA_TYPE}."


class ImportUnreadable(ProblemError):
    """422 ``import-unreadable``: the file cannot be read at all."""

    def __init__(self, detail: str) -> None:
        super().__init__(422, "import-unreadable", "Unprocessable Content", detail)


class ImportMediaTypeRefused(ProblemError):
    """415 ``unsupported-media-type``: the body is neither CSV nor JSON (never echoed)."""

    def __init__(self) -> None:
        super().__init__(
            415, "unsupported-media-type", "Unsupported Media Type", MEDIA_TYPE_REFUSED
        )


@dataclass(frozen=True)
class RowError:
    """One problem of one row: ``field`` is a column of the file, or None for the whole row."""

    row: int
    field: str | None
    problem: str


def sort_errors(errors: Sequence[RowError], columns: Sequence[str]) -> tuple[RowError, ...]:
    """Row order, then ``columns`` order (a whole-row problem first); one problem per field."""
    order = {name: index for index, name in enumerate(columns)}
    unique: dict[tuple[int, str | None], RowError] = {}
    for error in errors:
        unique.setdefault((error.row, error.field), error)
    return tuple(
        sorted(
            unique.values(),
            key=lambda e: (e.row, -1 if e.field is None else order.get(e.field, len(order))),
        )
    )


def media_type_of(content_type: str | None) -> str:
    """The supported media type of a ``Content-Type`` header (parameters ignored), else 415."""
    normalised = (content_type or "").split(";", 1)[0].strip().lower()
    if normalised not in MEDIA_TYPES:
        raise ImportMediaTypeRefused()
    return normalised


def decode_text(body: bytes) -> str:
    """Strict UTF-8 (a byte order mark is dropped); a NUL anywhere makes the file unreadable."""
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImportUnreadable(NOT_UTF8) from exc
    if "\x00" in text:
        raise ImportUnreadable(NUL_IN_FILE)
    return text


def csv_rows(text: str, *, broken_detail: str) -> Iterator[list[str]]:
    """The cells of every CSV row that holds more than spaces, as written (not stripped).

    Raises ``ImportUnreadable(broken_detail)`` for broken CSV or a cell above
    :data:`CSV_FIELD_SIZE_LIMIT`.
    """
    csv.field_size_limit(CSV_FIELD_SIZE_LIMIT)
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        for cells in reader:
            if any(cell.strip() for cell in cells):
                yield cells
    except csv.Error as exc:
        raise ImportUnreadable(broken_detail) from exc


def load_json_document(text: str) -> object:
    """The JSON document through the strict loader; anything it refuses is unreadable."""
    try:
        return load_json(text)
    except ValueError as exc:  # JSONDecodeError, duplicate keys, NaN, nesting too deep
        raise ImportUnreadable(JSON_BROKEN) from exc


__all__ = [
    "CSV_FIELD_SIZE_LIMIT",
    "CSV_MEDIA_TYPE",
    "JSON_BROKEN",
    "JSON_MEDIA_TYPE",
    "MEDIA_TYPES",
    "MEDIA_TYPE_REFUSED",
    "NOT_UTF8",
    "NUL_IN_FILE",
    "ImportMediaTypeRefused",
    "ImportUnreadable",
    "RowError",
    "csv_rows",
    "decode_text",
    "load_json_document",
    "media_type_of",
    "sort_errors",
]
