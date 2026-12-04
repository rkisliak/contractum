"""Abbreviation lists: the built-in list for everyone and one list per Organization (GLOS-10, D-19).

The built-in list (``dc_odcs.terms.BUILTIN_ABBREVIATIONS``, "cust" for "customer", "amt" for
"amount" and so on) applies to every term. Each Organization can extend it with its own short
forms in ``glossary_abbreviation`` rows keyed by ``organization_id``. A list belongs to one
Organization only:

* **Reading.** ``list_abbreviations`` returns the built-in rows and the rows of the Organizations
  the caller may read terms in: the caller's ``glossary:read-approved`` or ``glossary:read`` scope
  covers the Organization folder, or the folder is an ancestor of that scope (a Team user reads
  its Organization's list). Trimmed in SQL; never another Organization's rows, never a count.
* **Changing.** ``add_abbreviation`` and ``remove_abbreviation`` run at an Organization folder for
  a holder of ``glossary:curate`` there (the route checks it), each with one audit event scoped
  to the Organization's chain. A short form already in the Organization's list or in the
  built-in list is 409 ``abbreviation-exists``.
* **Search.** Each term's abbreviation keys come from its own Organization's list plus the
  built-in list (ROOT terms: the built-in list only). A change rebuilds the abbreviation keys of
  that Organization's terms in the same transaction (``keys.rebuild_organization_keys``), so the
  next search sees it and no other Organization's search changes.

**Locks.** A list change takes a transaction-scoped advisory lock on the Organization's list,
then a share lock on every term of the Organization (in id order), then writes. A new term reads
the list under the same advisory lock in shared mode (``share_organization_list``); an approval
or a new proposal of an existing term reads it under that term's row lock. So a key rebuild and a
list change never miss each other, and two list changes of one Organization run one after the
other. The folder purge takes the advisory lock in exclusive mode before it locks the folder's
terms (``hold_organization_list``), then removes the list of a deleted Organization.
"""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from dc_auth.authorizer import FolderFacts, FolderScope
from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork
from dc_odcs.terms import BUILTIN_ABBREVIATIONS, normalise_name
from sqlalchemy import (
    BigInteger,
    ColumnElement,
    DateTime,
    Text,
    all_,
    any_,
    cast,
    column,
    func,
    literal,
    null,
    or_,
    select,
    true,
    tuple_,
    union_all,
    values,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.candidates import mark_dirty
from dc_contracts.glossary.events import (
    ABBREVIATION_ADDED,
    ABBREVIATION_AGGREGATE,
    ABBREVIATION_REMOVED,
)
from dc_contracts.glossary.keys import organization_terms, rebuild_organization_keys
from dc_contracts.glossary.models import GlossaryAbbreviation, GlossaryTerm
from dc_contracts.glossary.visibility import TermScopes

AbbreviationSource = Literal["builtin", "organization"]
BUILTIN: AbbreviationSource = "builtin"
ORGANIZATION: AbbreviationSource = "organization"

# The shape of a short form (the CHECK constraint of glossary_abbreviation says the same).
ABBR_PATTERN = r"^[a-z0-9]{1,12}$"
ABBR_MAX_CHARS = 12
EXPANSION_INPUT_MAX_CHARS = 64
EXPANSION_MAX_CHARS = 64
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_Q_LENGTH = 64
MAX_CURSOR_CHARS = 128

EXPANSION_NOT_ONE_WORD = "must be one word of letters or digits"
EXPANSION_SAME_AS_ABBR = "must differ from the abbreviation"

_ABBR = re.compile(ABBR_PATTERN)
_CURSOR = "b:"
_UUID_CHARS = 36
# Built-in rows sort before the Organization rows with the same short form.
_BUILTIN_SORT_ID = uuid.UUID(int=0)
_LOCK_NAMESPACE = "glossary-abbreviations:"
# Byte order, so the keyset order never depends on the database's collation.
_ORDER_COLLATION = "C"


# ---- input ----------------------------------------------------------------------------------


def normalise_expansion(text: str) -> str:
    """The word a short form stands for, normalised like a term name (``normalise_name``).

    Search compares normalised words, so "Settlements" is stored as "settlement". The result must
    be one word of 1 to :data:`EXPANSION_MAX_CHARS` letters or digits, else ``ValueError``.
    """
    word = normalise_name(text)
    if not word or len(word) > EXPANSION_MAX_CHARS or not word.isalnum():
        raise ValueError(EXPANSION_NOT_ONE_WORD)
    return word


def abbreviation_exists() -> ProblemError:
    """409: the short form is in the Organization's list already, or in the built-in list."""
    return ProblemError(
        409,
        "abbreviation-exists",
        "Conflict",
        "The abbreviation is already in the built-in list or in this Organization's list.",
    )


# ---- locks ----------------------------------------------------------------------------------


def _lock_id(organization_id: uuid.UUID) -> ColumnElement[int]:
    seed = cast(literal(0), BigInteger)
    return func.hashtextextended(literal(f"{_LOCK_NAMESPACE}{organization_id}"), seed)


async def share_organization_list(session: AsyncSession, organization_id: uuid.UUID | None) -> None:
    """Hold the Organization list's lock in shared mode until the transaction ends.

    A new term takes it before reading the list for its keys, so a list change in flight either
    finished before (the term reads the new list) or waits for the term (and then rebuilds it).
    Nothing to lock at ROOT.
    """
    if organization_id is not None:
        await session.execute(select(func.pg_advisory_xact_lock_shared(_lock_id(organization_id))))


async def hold_organization_list(session: AsyncSession, organization_id: uuid.UUID) -> None:
    """Hold the Organization list's lock in exclusive mode until the transaction ends.

    The list lock alone, without the term locks: the folder purge takes it before it locks the
    folder's terms (the order a list change uses too), then removes the list.
    """
    await session.execute(select(func.pg_advisory_xact_lock(_lock_id(organization_id))))


async def lock_organization_list(session: AsyncSession, organization_id: uuid.UUID) -> None:
    """Hold the Organization list's lock and a share lock on each of its terms (a list change).

    The advisory lock serialises list changes and waits for new terms; the row locks, taken in id
    order, wait for approvals and new proposals of existing terms and keep them waiting until the
    rebuild commits.
    """
    await hold_organization_list(session, organization_id)
    await session.execute(
        select(GlossaryTerm.id)
        .where(organization_terms(organization_id))
        .order_by(GlossaryTerm.id)
        .with_for_update(read=True)
    )


# ---- reads ----------------------------------------------------------------------------------


async def organization_abbreviations(
    session: AsyncSession, organization_id: uuid.UUID | None
) -> dict[str, str]:
    """One Organization's list as short form to word (empty at ROOT, which has no list)."""
    if organization_id is None:
        return {}
    rows = (
        await session.execute(
            select(GlossaryAbbreviation.abbr, GlossaryAbbreviation.expansion).where(
                GlossaryAbbreviation.organization_id == organization_id
            )
        )
    ).all()
    return {row.abbr: row.expansion for row in rows}


def _uuid_array(ids: frozenset[uuid.UUID] | set[uuid.UUID]) -> ColumnElement[list[uuid.UUID]]:
    return literal(sorted(ids, key=str), ARRAY(PG_UUID(as_uuid=True)))


def readable_organizations_clause(scopes: TermScopes) -> ColumnElement[bool] | None:
    """The Organizations whose list the caller reads, as a WHERE clause over the list rows.

    An Organization folder's chain is ROOT and itself, and ROOT never blocks inheritance, so a
    scope's ``all`` covers every Organization outside its excluded subtrees. ``None`` when the
    caller reads no Organization (then only the built-in rows are listed).
    """
    parts: list[ColumnElement[bool]] = []
    ids: set[uuid.UUID] = set(scopes.ancestors)
    scope: FolderScope
    for scope in (scopes.read_approved, scopes.read):
        ids |= scope.folder_ids
        if scope.all:
            if scope.excluded_subtrees:
                excluded = _uuid_array(scope.excluded_subtrees)
                parts.append(GlossaryAbbreviation.organization_id != all_(excluded))
            else:
                parts.append(true())
    if ids:
        parts.append(GlossaryAbbreviation.organization_id == any_(_uuid_array(ids)))
    return or_(*parts) if parts else None


def _invalid_cursor() -> ProblemError:
    return ProblemError(
        422,
        "validation-error",
        "Unprocessable Content",
        "The request failed validation.",
        errors=[{"pointer": "/query/cursor", "detail": "cursor is not valid"}],
    )


def encode_cursor(abbr: str, sort_id: uuid.UUID) -> str:
    """The list cursor: base64url (no padding) of ``b:<abbr>:<uuid>``.

    The uuid is the row's Organization id, or the nil uuid for a built-in row.
    """
    text = f"{_CURSOR}{abbr}:{sort_id}"
    return base64.urlsafe_b64encode(text.encode()).decode("ascii").rstrip("=")


def decode_cursor(raw: str) -> tuple[str, uuid.UUID]:
    """Inverse of :func:`encode_cursor`. Anything else (another list's cursor too) is a 422."""
    try:
        if len(raw) > MAX_CURSOR_CHARS:
            raise ValueError("cursor too long")
        padded = raw + "=" * (-len(raw) % 4)
        text = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True).decode(
            "utf-8", errors="strict"
        )
        if not text.startswith(_CURSOR):
            raise ValueError("another list's cursor")
        abbr, sep, id_text = text.removeprefix(_CURSOR).partition(":")
        if not sep or _ABBR.fullmatch(abbr) is None or len(id_text) != _UUID_CHARS:
            raise ValueError("bad position")
        position = abbr, uuid.UUID(id_text)
        if encode_cursor(*position) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, UnicodeError, binascii.Error:
        raise _invalid_cursor() from None
    return position


@dataclass(frozen=True)
class AbbreviationRow:
    """One listed short form: a built-in row has no id, Organization, author or date."""

    id: uuid.UUID | None
    abbr: str
    expansion: str
    source: AbbreviationSource
    organization_id: uuid.UUID | None
    added_by: str | None
    added_at: datetime | None


@dataclass(frozen=True)
class AbbreviationPage:
    items: list[AbbreviationRow]
    next_cursor: str | None


async def list_abbreviations(
    session: AsyncSession,
    scopes: TermScopes,
    *,
    organization_id: uuid.UUID | None = None,
    q: str | None = None,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> AbbreviationPage:
    """One page of the built-in rows and the readable Organizations' rows, by short form.

    ``organization_id`` keeps that Organization's rows only (with the built-in rows); one the
    caller may not read adds nothing, exactly like one without a list. ``q`` keeps rows whose
    short form or word contains it, case-insensitively. Order: short form, then the built-in row,
    then the Organization id; strict keyset cursor, no total.
    """
    after = decode_cursor(cursor) if cursor is not None else None
    builtin = values(
        column("abbr", Text), column("expansion", Text), name="builtin_abbreviation"
    ).data(sorted(BUILTIN_ABBREVIATIONS.items()))
    parts = [
        select(
            null().label("id"),
            builtin.c.abbr,
            builtin.c.expansion,
            literal(BUILTIN, Text).label("source"),
            null().label("organization_id"),
            null().label("added_by"),
            null().label("added_at"),
            literal(_BUILTIN_SORT_ID, PG_UUID(as_uuid=True)).label("sort_id"),
        )
    ]
    readable = readable_organizations_clause(scopes)
    if readable is not None:
        organization_rows = select(
            GlossaryAbbreviation.id,
            GlossaryAbbreviation.abbr,
            GlossaryAbbreviation.expansion,
            literal(ORGANIZATION, Text).label("source"),
            GlossaryAbbreviation.organization_id,
            GlossaryAbbreviation.created_by.label("added_by"),
            GlossaryAbbreviation.created_at.label("added_at"),
            GlossaryAbbreviation.organization_id.label("sort_id"),
        ).where(readable)
        if organization_id is not None:
            organization_rows = organization_rows.where(
                GlossaryAbbreviation.organization_id == organization_id
            )
        parts.append(organization_rows)
    rows_sq = union_all(*parts).subquery("abbreviation_row")
    abbr_order = rows_sq.c.abbr.collate(_ORDER_COLLATION)
    stmt = select(
        cast(rows_sq.c.id, PG_UUID(as_uuid=True)).label("id"),
        rows_sq.c.abbr,
        rows_sq.c.expansion,
        rows_sq.c.source,
        cast(rows_sq.c.organization_id, PG_UUID(as_uuid=True)).label("organization_id"),
        cast(rows_sq.c.added_by, Text).label("added_by"),
        cast(rows_sq.c.added_at, DateTime(timezone=True)).label("added_at"),
        rows_sq.c.sort_id,
    )
    if q:
        needle = q.casefold()
        stmt = stmt.where(
            or_(
                func.strpos(rows_sq.c.abbr, needle) > 0,
                func.strpos(rows_sq.c.expansion, needle) > 0,
            )
        )
    if after is not None:
        stmt = stmt.where(
            tuple_(abbr_order, rows_sq.c.sort_id)
            > tuple_(literal(after[0], Text).collate(_ORDER_COLLATION), literal(after[1]))
        )
    stmt = stmt.order_by(abbr_order, rows_sq.c.sort_id).limit(limit + 1)
    rows = (await session.execute(stmt)).all()
    page = rows[:limit]
    items = [
        AbbreviationRow(
            id=row.id,
            abbr=row.abbr,
            expansion=row.expansion,
            source=ORGANIZATION if row.source == ORGANIZATION else BUILTIN,
            organization_id=row.organization_id,
            added_by=row.added_by,
            added_at=row.added_at,
        )
        for row in page
    ]
    next_cursor = encode_cursor(page[-1].abbr, page[-1].sort_id) if len(rows) > limit else None
    return AbbreviationPage(items=items, next_cursor=next_cursor)


# ---- writes ---------------------------------------------------------------------------------


def _snapshot(row: GlossaryAbbreviation) -> dict[str, object]:
    return UnitOfWork.snapshot(row)


async def add_abbreviation(
    uow: UnitOfWork, organization: FolderFacts, abbr: str, expansion: str
) -> GlossaryAbbreviation:
    """Add ``abbr`` (already checked) standing for ``expansion`` (already normalised) to the
    Organization's list, rebuild its terms' abbreviation keys, and record one event."""
    session = uow.session
    await lock_organization_list(session, organization.id)
    current = await organization_abbreviations(session, organization.id)
    if abbr in BUILTIN_ABBREVIATIONS or abbr in current:
        raise abbreviation_exists()
    row = GlossaryAbbreviation(organization_id=organization.id, abbr=abbr, expansion=expansion)
    session.add(row)
    await session.flush()
    await rebuild_organization_keys(session, organization.id, {**current, abbr: expansion})
    # The candidate detector clusters this Organization again with the new list.
    await mark_dirty(session, [organization.id])
    uow.audit(
        ABBREVIATION_ADDED,
        ABBREVIATION_AGGREGATE,
        row.id,
        before=None,
        after=_snapshot(row),
        scope_path=organization.ancestor_ids,
    )
    return row


async def remove_abbreviation(
    uow: UnitOfWork, organization: FolderFacts, abbreviation_id: uuid.UUID
) -> GlossaryAbbreviation | None:
    """Remove one row of the Organization's list, rebuild its terms' abbreviation keys, and
    record one event. ``None`` when the Organization has no such row (the route's 404)."""
    session = uow.session
    await lock_organization_list(session, organization.id)
    row = (
        await session.execute(
            select(GlossaryAbbreviation).where(
                GlossaryAbbreviation.id == abbreviation_id,
                GlossaryAbbreviation.organization_id == organization.id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    before = _snapshot(row)
    await session.delete(row)
    await session.flush()
    remaining = await organization_abbreviations(session, organization.id)
    await rebuild_organization_keys(session, organization.id, remaining)
    await mark_dirty(session, [organization.id])
    uow.audit(
        ABBREVIATION_REMOVED,
        ABBREVIATION_AGGREGATE,
        abbreviation_id,
        before=before,
        after=None,
        scope_path=organization.ancestor_ids,
    )
    return row


__all__ = [
    "ABBR_MAX_CHARS",
    "ABBR_PATTERN",
    "BUILTIN",
    "DEFAULT_LIMIT",
    "EXPANSION_INPUT_MAX_CHARS",
    "EXPANSION_MAX_CHARS",
    "MAX_LIMIT",
    "MAX_Q_LENGTH",
    "ORGANIZATION",
    "AbbreviationPage",
    "AbbreviationRow",
    "AbbreviationSource",
    "abbreviation_exists",
    "add_abbreviation",
    "decode_cursor",
    "encode_cursor",
    "hold_organization_list",
    "list_abbreviations",
    "lock_organization_list",
    "normalise_expansion",
    "organization_abbreviations",
    "readable_organizations_clause",
    "remove_abbreviation",
    "share_organization_list",
]
