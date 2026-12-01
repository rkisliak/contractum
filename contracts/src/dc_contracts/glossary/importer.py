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
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Protocol, runtime_checkable

import uuid_utils.compat as uuid_compat
from dc_auth.authorizer import AuthorizerUnavailable, FolderFacts
from dc_auth.authz_wire import MAX_LOOKUP_NAME_LENGTH, PrincipalRef
from dc_auth.principal import Principal
from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork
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
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.events import IMPORT_AGGREGATE, IMPORT_COMPLETED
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
from dc_contracts.glossary.history import IMPORT_TERM_IDS_KEY
from dc_contracts.glossary.keys import term_key
from dc_contracts.glossary.matcher import (
    MEANING_KINDS,
    ConflictingTerm,
    chain_clause,
    meaning_keys,
    similar_terms,
)
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermKey
from dc_contracts.glossary.service import (
    RELATED_TERM_REFUSED,
    TermContent,
    first_visible,
    insert_proposed_term,
)
from dc_contracts.glossary.visibility import TermScopes, is_term_visible, unavailable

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
    names: list[tuple[int, str]] = []
    row_count = 0
    for row, record, extra in _records(text, media_type, caps):
        row_count = row
        if not isinstance(record, dict):
            errors.append(RowError(row, None, ROW_NOT_OBJECT))
            continue
        name = record.get("name")
        if isinstance(name, str):
            names.append((row, name))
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
    errors.extend(_check_names(rows, names))
    refused = {error.row for error in errors}
    rows = [parsed for parsed in rows if parsed.row not in refused]
    return ParsedImport(rows=tuple(rows), errors=sort_errors(errors), row_count=row_count)


def _check_names(rows: Sequence[ParsedRow], names: Sequence[tuple[int, str]]) -> list[RowError]:
    """A name needs a letter or digit, and two rows of one file never share a normalised name.

    The duplicate check reads every row's name text, also of rows with other problems, so both
    rows of a pair are reported.
    """
    errors = [
        RowError(parsed.row, "name", NAME_NO_LETTER)
        for parsed in rows
        if not term_key(parsed.data.name)
    ]
    by_key: defaultdict[str, list[int]] = defaultdict(list)
    for row, name in names:
        key = term_key(name)
        if key:
            by_key[key].append(row)
    duplicated = {row for group in by_key.values() if len(group) > 1 for row in group}
    errors.extend(RowError(row, "name", DUPLICATE_NAME) for row in sorted(duplicated))
    return errors


# ---- the check against the glossary ----------------------------------------------------------

# The import event lists at most this many created term ids (the rest get no import history row).
MAX_EVENT_TERM_IDS = 200


@runtime_checkable
class OwnerLookup(Protocol):
    """What the owner check needs from the authorizer (``RemoteAuthorizer.lookup_principals``)."""

    async def lookup_principals(
        self, principal: Principal, names: Sequence[str]
    ) -> Mapping[str, PrincipalRef]: ...


@dataclass(frozen=True)
class RowWarning:
    """A visible term that resembles the row's name (a near-duplicate, not an error)."""

    row: int
    similar_term_id: uuid.UUID
    similar_name: str
    folder_id: uuid.UUID


@dataclass(frozen=True)
class PlannedRow:
    row: int
    content: TermContent


@dataclass(frozen=True)
class ImportPlan:
    """The rows ready to import, every row problem and the near-duplicate warnings."""

    row_count: int
    rows: tuple[PlannedRow, ...]
    errors: tuple[RowError, ...]
    warnings: tuple[RowWarning, ...]
    content_sha256: str

    @property
    def ready(self) -> int:
        return len(self.rows)


@dataclass(frozen=True)
class ImportResult:
    import_id: uuid.UUID
    term_ids: tuple[uuid.UUID, ...]


async def _resolve_owners(
    directory: object, principal: Principal, rows: Sequence[ParsedRow]
) -> Mapping[str, PrincipalRef]:
    """The typed id of each owner name that matches exactly one active principal (D-14).

    Every distinct name goes to identity's found-only lookup (in chunks of its cap). An unknown and
    an ambiguous name are both simply absent, so they get one fixed row error. An identity outage
    is 503: an owner is never stored from a guess.
    """
    names = list(dict.fromkeys(parsed.data.owner for parsed in rows))
    if not names:
        return {}
    if not isinstance(directory, OwnerLookup):
        raise unavailable()
    try:
        return await directory.lookup_principals(principal, names)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc


def _uuid_or_none(text: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(text)
    except ValueError:
        return None


async def _related_candidates(
    session: AsyncSession,
    rows: Sequence[ParsedRow],
    folder_id: uuid.UUID,
    ancestor_ids: Sequence[uuid.UUID],
) -> tuple[dict[uuid.UUID, GlossaryTerm], dict[str, list[GlossaryTerm]]]:
    """Terms named by id, and approved terms of the folder chain by normalised name."""
    refs = {ref for parsed in rows for ref in parsed.data.related_terms}
    ids = {ident for ident in map(_uuid_or_none, refs) if ident is not None}
    keys = {term_key(ref) for ref in refs if _uuid_or_none(ref) is None} - {""}
    by_id: dict[uuid.UUID, GlossaryTerm] = {}
    if ids:
        found = await session.execute(select(GlossaryTerm).where(GlossaryTerm.id.in_(ids)))
        by_id = {term.id: term for term in found.scalars()}
    by_key: defaultdict[str, list[GlossaryTerm]] = defaultdict(list)
    if keys:
        named = await session.execute(
            select(GlossaryTermKey.key, GlossaryTerm)
            .join(GlossaryTerm, GlossaryTerm.id == GlossaryTermKey.term_id)
            .where(
                GlossaryTermKey.kind == "name",
                GlossaryTermKey.key.in_(keys),
                GlossaryTerm.state == "approved",
                chain_clause(folder_id, ancestor_ids),
            )
        )
        for key, term in named:
            by_key[key].append(term)
    return by_id, by_key


def _resolve_related(
    refs: Sequence[str],
    by_id: Mapping[uuid.UUID, GlossaryTerm],
    by_key: Mapping[str, Sequence[GlossaryTerm]],
    scopes: TermScopes,
) -> tuple[uuid.UUID, ...] | None:
    """The related term ids, or None when any reference is not one approved term the caller sees.

    An id names that term; a name names the approved term of the folder chain with that name, which
    must be exactly one the caller can see. Unknown, hidden, unapproved and ambiguous are alike.
    """
    resolved: list[uuid.UUID] = []
    for ref in refs:
        ident = _uuid_or_none(ref)
        if ident is not None:
            term = by_id.get(ident)
            candidates = [term] if term is not None and term.state == "approved" else []
        else:
            candidates = list(by_key.get(term_key(ref), ()))
        visible = [term for term in candidates if is_term_visible(term, scopes)]
        if len(visible) != 1 or visible[0].id in resolved:
            return None
        resolved.append(visible[0].id)
    return tuple(resolved)


async def _chain_conflicts_by_key(
    session: AsyncSession,
    folder_id: uuid.UUID,
    ancestor_ids: Sequence[uuid.UUID],
    keys: set[str],
) -> dict[str, list[ConflictingTerm]]:
    """Approved terms of the chain holding each key as a name or synonym, in one query."""
    if not keys:
        return {}
    rows = await session.execute(
        select(
            GlossaryTermKey.key,
            GlossaryTerm.id,
            GlossaryTerm.name,
            GlossaryTerm.folder_id,
            GlossaryTerm.ancestor_ids,
        )
        .join(GlossaryTerm, GlossaryTerm.id == GlossaryTermKey.term_id)
        .where(
            GlossaryTermKey.kind.in_(MEANING_KINDS),
            GlossaryTermKey.key.in_(keys),
            GlossaryTerm.state == "approved",
            chain_clause(folder_id, ancestor_ids),
        )
        .order_by(GlossaryTerm.id)
    )
    found: defaultdict[str, list[ConflictingTerm]] = defaultdict(list)
    for row in rows:
        found[row.key].append(
            ConflictingTerm(
                id=row.id,
                name=row.name,
                folder_id=row.folder_id,
                ancestor_ids=tuple(row.ancestor_ids),
            )
        )
    return found


async def plan_import(
    session: AsyncSession,
    parsed: ParsedImport,
    *,
    folder_id: uuid.UUID,
    ancestor_ids: Sequence[uuid.UUID],
    directory: object,
    principal: Principal,
    load_scopes: Callable[[], Awaitable[TermScopes]],
) -> ImportPlan:
    """Check the parsed rows against identity and the glossary; writes nothing.

    Owners resolve in one batched lookup (unknown or ambiguous: a row error on ``owner``). Related
    terms must each be one approved term the caller sees (``related_terms``). A name or synonym an
    approved term the caller sees in the folder chain already holds is a row error on ``name``; a
    hidden one is left to the approval, like a proposal through the API. Terms the caller sees that
    resemble the name are warnings (an exact approved match is the error instead).
    """
    errors = list(parsed.errors)
    owners = await _resolve_owners(directory, principal, parsed.rows)
    scopes = await load_scopes()
    by_id, by_key = await _related_candidates(session, parsed.rows, folder_id, ancestor_ids)
    keys_of = {p.row: meaning_keys(p.data.name, p.data.synonyms) for p in parsed.rows}
    conflicts = await _chain_conflicts_by_key(
        session, folder_id, ancestor_ids, {key for keys in keys_of.values() for key in keys}
    )
    planned: list[PlannedRow] = []
    warnings: list[RowWarning] = []
    for parsed_row in parsed.rows:
        row, data = parsed_row.row, parsed_row.data
        row_errors: list[RowError] = []
        held = [term for key in keys_of[row] for term in conflicts.get(key, ())]
        if first_visible(held, scopes) is not None:
            row_errors.append(RowError(row, "name", NAME_TAKEN))
        owner = owners.get(data.owner)
        if owner is None:
            row_errors.append(RowError(row, "owner", OWNER_UNKNOWN))
        related = _resolve_related(data.related_terms, by_id, by_key, scopes)
        if related is None:
            row_errors.append(RowError(row, "related_terms", RELATED_TERM_REFUSED))
        hits = await similar_terms(session, scopes, data.name, folder_id, ancestor_ids)
        warnings.extend(
            RowWarning(row, hit.term_id, hit.name, hit.folder_id)
            for hit in hits
            if not hit.blocking
        )
        errors.extend(row_errors)
        if row_errors or owner is None or related is None:
            continue
        planned.append(PlannedRow(row, _content(data, owner, related)))
    return ImportPlan(
        row_count=parsed.row_count,
        rows=tuple(planned),
        errors=sort_errors(errors),
        warnings=tuple(warnings),
        content_sha256=parsed.content_sha256,
    )


def _content(data: ImportRow, owner: PrincipalRef, related: tuple[uuid.UUID, ...]) -> TermContent:
    return TermContent(
        name=data.name,
        meaning=data.meaning,
        logical_type=data.logical_type,
        classification=data.classification,
        pii=data.pii,
        owner_type=owner.type,
        owner_id=owner.id,
        format=data.format,
        unit=data.unit,
        synonyms=data.synonyms,
        examples=data.examples,
        allowed_values=data.allowed_values,
        related_term_ids=related,
    )


async def apply_import(
    uow: UnitOfWork, facts: FolderFacts, plan: ImportPlan, *, actor_id: str
) -> ImportResult:
    """Propose every planned row in the caller's unit of work, then record one summary event.

    The caller refused a plan with any error. Each term lands ``proposed`` with version 1.0 and
    the import id on its version; the one ``glossary_import.completed`` event carries the folder,
    the count, at most :data:`MAX_EVENT_TERM_IDS` term ids and the content hash, never a name or
    a meaning.
    """
    import_id = uuid_compat.uuid7()
    term_ids: list[uuid.UUID] = []
    for planned in plan.rows:
        term, _version = await insert_proposed_term(
            uow.session, facts, planned.content, actor_id=actor_id, import_id=import_id
        )
        term_ids.append(term.id)
    uow.audit(
        IMPORT_COMPLETED,
        IMPORT_AGGREGATE,
        import_id,
        before=None,
        after={
            "folder_id": str(facts.id),
            "count": len(term_ids),
            IMPORT_TERM_IDS_KEY: [str(term_id) for term_id in term_ids[:MAX_EVENT_TERM_IDS]],
            "content_sha256": plan.content_sha256,
        },
        scope_path=facts.ancestor_ids,
    )
    return ImportResult(import_id=import_id, term_ids=tuple(term_ids))


__all__ = [
    "CSV_MEDIA_TYPE",
    "FIELD_PROBLEMS",
    "FIELD_SIZE_LIMIT",
    "IMPORT_COLUMNS",
    "JSON_MEDIA_TYPE",
    "LIST_COLUMNS",
    "MAX_EVENT_TERM_IDS",
    "MEDIA_TYPES",
    "REQUIRED_COLUMNS",
    "ImportCaps",
    "ImportMediaTypeRefused",
    "ImportPlan",
    "ImportResult",
    "ImportRow",
    "ImportTooManyRows",
    "ImportUnreadable",
    "OwnerLookup",
    "ParsedImport",
    "ParsedRow",
    "PlannedRow",
    "RowError",
    "RowWarning",
    "apply_import",
    "media_type_of",
    "parse_import",
    "plan_import",
    "sort_errors",
]
