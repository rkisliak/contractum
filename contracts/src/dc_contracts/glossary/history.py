"""The data behind a term page's Versions and History tabs.

**Versions.** ``term_versions`` lists a term's versions newest first (version ids are UUIDv7, so
the id order is the order they were proposed in). A caller who reads approved terms gets the
approved and superseded versions; a caller whose ``glossary:read`` scope covers the term's folder
also gets the proposed, rejected and withdrawn ones. The route decides which.

**History.** ``term_history`` reads contracts' own outbox rows, not the audit service: Data
Stewards and editors do not hold the audit query permission, and the outbox keeps every row after
the relay publishes it (the relay only sets ``published_at``). The rows are the term's own
(``aggregate_type`` ``glossary_term`` and ``aggregate_id`` the term id) plus the glossary imports
whose ``after`` lists the term id under ``IMPORT_TERM_IDS_KEY``. Each row is projected through
``HISTORY_FIELDS``: who, when, the action and only the allow-listed keys of ``after`` (top level
and its ``version`` snapshot). A key outside the list never leaves this module, even if an event
carried one, and a value of an unexpected type is dropped. Term events never carry the meaning,
examples, synonyms, allowed values or a reason in the first place (``glossary.events``).

Both lists use strict keyset cursors (one position, one cursor; anything else is a 422 at
``/query/cursor``) and carry no total. Two partial indexes of migration 0021 serve the history
query, so a read never scans the whole outbox.
"""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Select,
    Text,
    and_,
    cast,
    literal,
    literal_column,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.events import IMPORT_AGGREGATE, TERM_AGGREGATE
from dc_contracts.glossary.models import GlossaryTermVersion
from dc_contracts.glossary.service import RELEASED_VERSION_STATES, field_error
from dc_contracts.models import OutboxEvent

# The key of a glossary import event's ``after`` that lists the created term ids (as text); the
# import writes its event with it, and a term's history finds that import by it.
IMPORT_TERM_IDS_KEY = "term_ids"
# The only keys of an event's ``after`` (and of its ``version`` snapshot) a history entry shows.
HISTORY_FIELDS: tuple[str, ...] = (
    "major",
    "minor",
    "state",
    "change_type",
    "classification",
    "pii",
    "self_approved",
    "classification_lowered",
    "changed_fields",
    "replaced_by_term_id",
    "review_by",
)
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_CURSOR_CHARS = 128
# Allow-listed text values are short codes (states, change types, levels, column names).
MAX_TEXT_CHARS = 64
MAX_CHANGED_FIELDS = 32
_VERSION_CURSOR = "v:"
_HISTORY_CURSOR = "h:"


# ---- cursors --------------------------------------------------------------------------------


def _invalid_cursor() -> Exception:
    return field_error("/query/cursor", "cursor is not valid")


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode("ascii").rstrip("=")


def _unb64(raw: str) -> str:
    if len(raw) > MAX_CURSOR_CHARS:
        raise ValueError("cursor too long")
    padded = raw + "=" * (-len(raw) % 4)
    return base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True).decode(
        "utf-8", errors="strict"
    )


def encode_version_cursor(version_id: uuid.UUID) -> str:
    """The versions cursor: base64url (no padding) of ``v:<uuid>``."""
    return _b64(f"{_VERSION_CURSOR}{version_id}")


def decode_version_cursor(raw: str) -> uuid.UUID:
    """Inverse of :func:`encode_version_cursor`. Anything else is a 422."""
    try:
        text = _unb64(raw)
        if not text.startswith(_VERSION_CURSOR):
            raise ValueError("not a versions cursor")
        version_id = uuid.UUID(text.removeprefix(_VERSION_CURSOR))
        if encode_version_cursor(version_id) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, UnicodeError, binascii.Error:
        raise _invalid_cursor() from None
    return version_id


# The outbox id is a bigint: a larger number would fail in the database.
_MAX_ROW_ID = 2**63 - 1


def encode_history_cursor(row_id: int) -> str:
    """The history cursor: base64url (no padding) of ``h:<outbox row id>``."""
    return _b64(f"{_HISTORY_CURSOR}{row_id}")


def decode_history_cursor(raw: str) -> int:
    """Inverse of :func:`encode_history_cursor`. Anything else is a 422."""
    try:
        text = _unb64(raw)
        if not text.startswith(_HISTORY_CURSOR):
            raise ValueError("not a history cursor")
        digits = text.removeprefix(_HISTORY_CURSOR)
        if not digits.isascii() or not digits.isdigit():
            raise ValueError("not a row id")
        row_id = int(digits)
        if not 1 <= row_id <= _MAX_ROW_ID or encode_history_cursor(row_id) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, UnicodeError, binascii.Error:
        raise _invalid_cursor() from None
    return row_id


# ---- versions -------------------------------------------------------------------------------


@dataclass(frozen=True)
class VersionPage:
    items: list[GlossaryTermVersion]
    next_cursor: str | None


async def term_versions(
    session: AsyncSession,
    term_id: uuid.UUID,
    *,
    include_unreleased: bool,
    limit: int,
    cursor: str | None,
) -> VersionPage:
    """A page of the term's versions, newest first.

    ``include_unreleased`` adds proposed, rejected and withdrawn versions; without it only the
    approved and superseded versions are listed.
    """
    after = decode_version_cursor(cursor) if cursor is not None else None
    stmt = select(GlossaryTermVersion).where(GlossaryTermVersion.term_id == term_id)
    if not include_unreleased:
        stmt = stmt.where(GlossaryTermVersion.state.in_(RELEASED_VERSION_STATES))
    if after is not None:
        stmt = stmt.where(GlossaryTermVersion.id < after)
    stmt = stmt.order_by(GlossaryTermVersion.id.desc()).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars())
    more = len(rows) > limit
    items = rows[:limit]
    return VersionPage(
        items=items,
        next_cursor=encode_version_cursor(items[-1].id) if more else None,
    )


# ---- history --------------------------------------------------------------------------------


@dataclass(frozen=True)
class HistoryEntry:
    """One event of a term, reduced to the allow-listed facts."""

    event_id: uuid.UUID
    occurred_at: datetime
    action: str
    actor_type: str
    actor_id: str
    major: int | None = None
    minor: int | None = None
    term_state: str | None = None
    version_state: str | None = None
    change_type: str | None = None
    classification: str | None = None
    pii: bool | None = None
    self_approved: bool | None = None
    classification_lowered: bool | None = None
    changed_fields: tuple[str, ...] = ()
    replaced_by_term_id: uuid.UUID | None = None
    review_by: date | None = None


@dataclass(frozen=True)
class HistoryPage:
    items: list[HistoryEntry]
    next_cursor: str | None


def allowed(source: object) -> dict[str, Any]:
    """The keys of ``source`` named in ``HISTORY_FIELDS``; nothing for a non-mapping."""
    if not isinstance(source, Mapping):
        return {}
    return {key: source[key] for key in HISTORY_FIELDS if key in source}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= MAX_TEXT_CHARS else None


def _number(value: object) -> int | None:
    # bool is an int subclass: a flag is never a version number.
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _uuid(value: object) -> uuid.UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _field_names(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    names = [name for name in (_text(item) for item in value) if name is not None]
    return tuple(names[:MAX_CHANGED_FIELDS])


def project(
    *,
    event_id: uuid.UUID,
    occurred_at: datetime,
    action: str,
    actor: Mapping[str, Any],
    after: object,
) -> HistoryEntry:
    """An outbox row as a history entry: the allow-listed keys of ``after`` only, typed."""
    term = allowed(after)
    version = allowed(after.get("version")) if isinstance(after, Mapping) else {}
    return HistoryEntry(
        event_id=event_id,
        occurred_at=occurred_at,
        action=action,
        actor_type=str(actor.get("type", "")),
        actor_id=str(actor.get("id", "")),
        major=_number(version.get("major")),
        minor=_number(version.get("minor")),
        term_state=_text(term.get("state")),
        version_state=_text(version.get("state")),
        change_type=_text(version.get("change_type")),
        classification=_text(version.get("classification")),
        pii=_flag(version.get("pii")),
        self_approved=_flag(version.get("self_approved")),
        classification_lowered=_flag(version.get("classification_lowered")),
        changed_fields=_field_names(term.get("changed_fields")),
        replaced_by_term_id=_uuid(term.get("replaced_by_term_id")),
        review_by=_date(term.get("review_by")),
    )


def _inline(text: str) -> ColumnElement[str]:
    """A fixed module constant written into the SQL text, never a bound parameter.

    The partial indexes are chosen only when the planner sees the constant itself: a generic
    plan of a prepared statement cannot prove ``aggregate_type = $1`` matches an index predicate.
    """
    if "'" in text:
        raise ValueError("a constant must not contain a quote")
    return literal_column(f"'{text}'", Text)


def history_statement(term_id: uuid.UUID, *, before: int | None, limit: int) -> Select[Any]:
    """The outbox rows of the term and of the imports that list it, newest first."""
    term_key = str(term_id)
    stmt = select(
        OutboxEvent.id,
        OutboxEvent.event_id,
        OutboxEvent.occurred_at,
        OutboxEvent.action,
        OutboxEvent.actor,
        OutboxEvent.after,
    ).where(
        or_(
            and_(
                OutboxEvent.aggregate_type == _inline(TERM_AGGREGATE),
                OutboxEvent.aggregate_id == term_key,
            ),
            and_(
                OutboxEvent.aggregate_type == _inline(IMPORT_AGGREGATE),
                OutboxEvent.after.op("->")(_inline(IMPORT_TERM_IDS_KEY)).op("@>")(
                    cast(literal(json.dumps([term_key]), Text), JSONB)
                ),
            ),
        )
    )
    if before is not None:
        stmt = stmt.where(OutboxEvent.id < before)
    return stmt.order_by(OutboxEvent.id.desc()).limit(limit + 1)


async def term_history(
    session: AsyncSession, term_id: uuid.UUID, *, limit: int, cursor: str | None
) -> HistoryPage:
    """A page of the term's events from the outbox, newest first (by outbox row id)."""
    before = decode_history_cursor(cursor) if cursor is not None else None
    stmt = history_statement(term_id, before=before, limit=limit)
    rows: Sequence[Any] = (await session.execute(stmt)).all()
    more = len(rows) > limit
    page = rows[:limit]
    return HistoryPage(
        items=[
            project(
                event_id=row.event_id,
                occurred_at=row.occurred_at,
                action=row.action,
                actor=row.actor if isinstance(row.actor, Mapping) else {},
                after=row.after,
            )
            for row in page
        ],
        next_cursor=encode_history_cursor(page[-1].id) if more else None,
    )
