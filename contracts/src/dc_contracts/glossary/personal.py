"""The caller's own glossary lists: terms overdue for review, proposals and decision notices.

**Overdue.** ``overdue_terms`` lists approved terms whose review date lies before today (UTC) and
that the caller answers for: the owner of the term's approved version is one of the caller's
grantee identities (the user itself or a group it belongs to, from identity's ``grantees``), or the
caller's ``glossary:approve`` scope covers the term's folder (the Data Stewards of the folder and
above, and the Global admin). The rows are also trimmed by the visibility rule, so nobody learns of
a term they could not open. Most overdue first by ``(review_by, id)`` with the strict
``o:<YYYY-MM-DD>:<uuid>`` cursor and no total. An overdue term changes nothing else: it stays
readable, resolvable and usable.

**My proposals.** ``my_proposals`` lists every version the caller proposed (any state, any term),
newest first by version id (UUIDv7, so the id order is the order they were proposed in), with the
strict ``m:<uuid>`` cursor. ``proposed_by`` equals the caller in SQL; nobody else's row is read.

**Notices.** ``proposal_notices`` lists the caller's proposals that someone else approved or
rejected in the last ``NOTICE_DAYS`` days and that the caller has not dismissed, newest decision
first by ``(decided_at, id)`` with the strict ``d:<microseconds>:<uuid>`` cursor. A decision the
caller made on their own proposal (a Global admin approving their own) is not a notice: they
already know it. ``dismiss_notice`` stores a ``glossary_notice_dismissal`` row for the caller (a
preference, no audit event); dismissing twice changes nothing. Notices are in-app only: this
module sends nothing.
"""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from dc_auth.authorizer import FolderScope
from sqlalchemy import ColumnElement, and_, exists, func, literal, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from dc_contracts.glossary.models import (
    GlossaryNoticeDismissal,
    GlossaryTerm,
    GlossaryTermVersion,
)
from dc_contracts.glossary.service import field_error, not_found
from dc_contracts.glossary.visibility import TermScopes, visible_terms_clause
from dc_contracts.search import scope_clause

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_CURSOR_CHARS = 128
# A decision stays a notice this many days after it was made.
NOTICE_DAYS = 30
# Versions someone decided: approved (and later superseded) or rejected. Withdrawn has no decider.
DECIDED_STATES = ("approved", "superseded", "rejected")
_OVERDUE_CURSOR = "o:"
_MINE_CURSOR = "m:"
_NOTICE_CURSOR = "d:"
_UUID_CHARS = 36
_ISO_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
# Microseconds since the epoch: no sign, no leading zero, at most 18 digits.
_MICROS = re.compile(r"^(0|[1-9][0-9]{0,17})$")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_MICROSECOND = timedelta(microseconds=1)


# ---- cursors --------------------------------------------------------------------------------


def _invalid_cursor() -> Exception:
    return field_error("/query/cursor", "cursor is not valid")


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode("ascii").rstrip("=")


def _unb64(raw: str, prefix: str) -> str:
    """The cursor text after ``prefix``; any malformed input raises ``ValueError``."""
    if len(raw) > MAX_CURSOR_CHARS:
        raise ValueError("cursor too long")
    padded = raw + "=" * (-len(raw) % 4)
    text = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True).decode(
        "utf-8", errors="strict"
    )
    if not text.startswith(prefix):
        raise ValueError("another list's cursor")
    return text.removeprefix(prefix)


def _uuid(text: str) -> uuid.UUID:
    if len(text) != _UUID_CHARS:
        raise ValueError("bad id")
    return uuid.UUID(text)


def encode_overdue_cursor(review_by: date, term_id: uuid.UUID) -> str:
    """The overdue cursor: base64url (no padding) of ``o:<YYYY-MM-DD>:<uuid>``."""
    return _b64(f"{_OVERDUE_CURSOR}{review_by.isoformat()}:{term_id}")


def decode_overdue_cursor(raw: str) -> tuple[date, uuid.UUID]:
    """Inverse of :func:`encode_overdue_cursor`. Anything else is a 422."""
    try:
        day_text, sep, id_text = _unb64(raw, _OVERDUE_CURSOR).partition(":")
        if not sep or _ISO_DATE.fullmatch(day_text) is None:
            raise ValueError("bad position")
        position = date.fromisoformat(day_text), _uuid(id_text)
        if encode_overdue_cursor(*position) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, UnicodeError, binascii.Error:
        raise _invalid_cursor() from None
    return position


def encode_mine_cursor(version_id: uuid.UUID) -> str:
    """The my-proposals cursor: base64url (no padding) of ``m:<uuid>``."""
    return _b64(f"{_MINE_CURSOR}{version_id}")


def decode_mine_cursor(raw: str) -> uuid.UUID:
    """Inverse of :func:`encode_mine_cursor`. Anything else is a 422."""
    try:
        version_id = _uuid(_unb64(raw, _MINE_CURSOR))
        if encode_mine_cursor(version_id) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, UnicodeError, binascii.Error:
        raise _invalid_cursor() from None
    return version_id


def _micros(moment: datetime) -> int:
    return (moment - _EPOCH) // _ONE_MICROSECOND


def encode_notice_cursor(decided_at: datetime, version_id: uuid.UUID) -> str:
    """The notices cursor: base64url (no padding) of ``d:<microseconds>:<uuid>``."""
    return _b64(f"{_NOTICE_CURSOR}{_micros(decided_at)}:{version_id}")


def decode_notice_cursor(raw: str) -> tuple[datetime, uuid.UUID]:
    """Inverse of :func:`encode_notice_cursor`. Anything else is a 422."""
    try:
        micros_text, sep, id_text = _unb64(raw, _NOTICE_CURSOR).partition(":")
        if not sep or _MICROS.fullmatch(micros_text) is None:
            raise ValueError("bad position")
        position = _EPOCH + timedelta(microseconds=int(micros_text)), _uuid(id_text)
        if encode_notice_cursor(*position) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, OverflowError, UnicodeError, binascii.Error:
        raise _invalid_cursor() from None
    return position


# ---- overdue --------------------------------------------------------------------------------


@dataclass(frozen=True)
class OverdueItem:
    """An overdue term with its approved version; ``is_owner``: the caller answers as owner."""

    term: GlossaryTerm
    version: GlossaryTermVersion
    review_by: date
    days_overdue: int
    is_owner: bool


@dataclass(frozen=True)
class OverduePage:
    items: list[OverdueItem]
    next_cursor: str | None


def is_owner(version: GlossaryTermVersion, grantees: Collection[tuple[str, str]]) -> bool:
    """Whether the version's owner is one of the caller's grantee identities."""
    return (version.owner_type, version.owner_id) in grantees


def _owner_clause(grantees: Collection[tuple[str, str]]) -> ColumnElement[bool] | None:
    if not grantees:
        return None
    return tuple_(GlossaryTermVersion.owner_type, GlossaryTermVersion.owner_id).in_(
        sorted(grantees)
    )


def overdue_clause(
    *,
    today: date,
    grantees: Collection[tuple[str, str]],
    approve: FolderScope,
    scopes: TermScopes,
) -> ColumnElement[bool] | None:
    """Overdue approved terms the caller owns or stewards and may see; ``None``: none can be."""
    visible = visible_terms_clause(scopes, ("approved",))
    if visible is None:
        return None
    answers = [
        clause
        for clause in (
            _owner_clause(grantees),
            scope_clause(
                approve, folder_col=GlossaryTerm.folder_id, ancestors_col=GlossaryTerm.ancestor_ids
            ),
        )
        if clause is not None
    ]
    if not answers:
        return None
    return and_(
        GlossaryTerm.state == "approved",
        GlossaryTerm.review_by < today,
        visible,
        or_(*answers),
    )


async def overdue_terms(
    session: AsyncSession,
    *,
    today: date,
    grantees: Collection[tuple[str, str]],
    approve: FolderScope,
    scopes: TermScopes,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> OverduePage:
    """One page of the caller's overdue terms, most overdue first."""
    after = decode_overdue_cursor(cursor) if cursor is not None else None
    clause = overdue_clause(today=today, grantees=grantees, approve=approve, scopes=scopes)
    if clause is None:  # nothing the caller answers for: an empty page without a query
        return OverduePage(items=[], next_cursor=None)
    stmt = (
        select(GlossaryTerm, GlossaryTermVersion)
        .join(GlossaryTermVersion, GlossaryTermVersion.id == GlossaryTerm.current_version_id)
        .where(clause)
    )
    if after is not None:
        position = tuple_(GlossaryTerm.review_by, GlossaryTerm.id)
        stmt = stmt.where(position > tuple_(literal(after[0]), literal(after[1])))
    stmt = stmt.order_by(GlossaryTerm.review_by, GlossaryTerm.id)
    # limit + 1: the extra row only says "there is a next page"; it is never returned.
    rows = (await session.execute(stmt.limit(limit + 1))).all()
    page = rows[:limit]
    # The clause only selects terms with a review date (``review_by < today``).
    items = [
        OverdueItem(
            term=term,
            version=version,
            review_by=term.review_by,
            days_overdue=(today - term.review_by).days,
            is_owner=is_owner(version, grantees),
        )
        for term, version in page
        if term.review_by is not None
    ]
    next_cursor = None
    if len(rows) > limit and items:
        last = items[-1]
        next_cursor = encode_overdue_cursor(last.review_by, last.term.id)
    return OverduePage(items=items, next_cursor=next_cursor)


# ---- my proposals ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProposalItem:
    """One of the caller's proposals, with the number of the version it changed (None: new)."""

    version: GlossaryTermVersion
    folder_id: uuid.UUID
    term_state: str
    base_version: str | None


@dataclass(frozen=True)
class ProposalPage:
    items: list[ProposalItem]
    next_cursor: str | None


async def my_proposals(
    session: AsyncSession,
    actor_id: str,
    *,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> ProposalPage:
    """One page of every version the caller proposed, newest first."""
    after = decode_mine_cursor(cursor) if cursor is not None else None
    base = aliased(GlossaryTermVersion, name="base")
    stmt = (
        select(
            GlossaryTermVersion, GlossaryTerm.folder_id, GlossaryTerm.state, base.major, base.minor
        )
        .join(GlossaryTerm, GlossaryTerm.id == GlossaryTermVersion.term_id)
        .outerjoin(base, base.id == GlossaryTermVersion.base_version_id)
        .where(GlossaryTermVersion.proposed_by == actor_id)
    )
    if after is not None:
        stmt = stmt.where(GlossaryTermVersion.id < after)
    stmt = stmt.order_by(GlossaryTermVersion.id.desc())
    rows = (await session.execute(stmt.limit(limit + 1))).all()
    page = rows[:limit]
    items = [
        ProposalItem(
            version=row.GlossaryTermVersion,
            folder_id=row.folder_id,
            term_state=row.state,
            base_version=f"{row.major}.{row.minor}" if row.major is not None else None,
        )
        for row in page
    ]
    next_cursor = None
    if len(rows) > limit:
        next_cursor = encode_mine_cursor(page[-1].GlossaryTermVersion.id)
    return ProposalPage(items=items, next_cursor=next_cursor)


# ---- notices --------------------------------------------------------------------------------


@dataclass(frozen=True)
class NoticeItem:
    """A decision on one of the caller's proposals."""

    version: GlossaryTermVersion
    folder_id: uuid.UUID
    decided_by: str
    decided_at: datetime


@dataclass(frozen=True)
class NoticePage:
    items: list[NoticeItem]
    next_cursor: str | None


def notices_clause(actor_id: str) -> ColumnElement[bool]:
    """Decisions by someone else on the caller's proposals, recent and not dismissed."""
    dismissed = exists().where(
        GlossaryNoticeDismissal.principal_id == actor_id,
        GlossaryNoticeDismissal.version_id == GlossaryTermVersion.id,
    )
    return and_(
        GlossaryTermVersion.proposed_by == actor_id,
        GlossaryTermVersion.state.in_(DECIDED_STATES),
        GlossaryTermVersion.decided_by.is_not(None),
        GlossaryTermVersion.decided_by != actor_id,
        GlossaryTermVersion.decided_at >= func.now() - timedelta(days=NOTICE_DAYS),
        ~dismissed,
    )


async def proposal_notices(
    session: AsyncSession,
    actor_id: str,
    *,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> NoticePage:
    """One page of the caller's notices, newest decision first."""
    after = decode_notice_cursor(cursor) if cursor is not None else None
    stmt = (
        select(GlossaryTermVersion, GlossaryTerm.folder_id)
        .join(GlossaryTerm, GlossaryTerm.id == GlossaryTermVersion.term_id)
        .where(notices_clause(actor_id))
    )
    if after is not None:
        position = tuple_(GlossaryTermVersion.decided_at, GlossaryTermVersion.id)
        stmt = stmt.where(position < tuple_(literal(after[0]), literal(after[1])))
    stmt = stmt.order_by(GlossaryTermVersion.decided_at.desc(), GlossaryTermVersion.id.desc())
    rows = (await session.execute(stmt.limit(limit + 1))).all()
    page = rows[:limit]
    # The clause only selects decided versions (``decided_by`` set, ``decided_at`` recent).
    items = [
        NoticeItem(
            version=version,
            folder_id=row.folder_id,
            decided_by=version.decided_by,
            decided_at=version.decided_at,
        )
        for row in page
        if (version := row.GlossaryTermVersion).decided_by is not None
        and version.decided_at is not None
    ]
    next_cursor = None
    if len(rows) > limit and items:
        last = items[-1]
        next_cursor = encode_notice_cursor(last.decided_at, last.version.id)
    return NoticePage(items=items, next_cursor=next_cursor)


async def dismiss_notice(session: AsyncSession, version_id: uuid.UUID, *, actor_id: str) -> None:
    """Hide the notice of a decided proposal of the caller's, for the caller only.

    A version the caller did not propose, or one nobody decided yet (so there is no notice), is
    the uniform 404. Dismissing twice keeps the first row (``ON CONFLICT DO NOTHING``). The row
    is a preference: no audit event.
    """
    row = (
        await session.execute(
            select(GlossaryTermVersion.proposed_by, GlossaryTermVersion.decided_by).where(
                GlossaryTermVersion.id == version_id
            )
        )
    ).one_or_none()
    if row is None or row.proposed_by != actor_id or row.decided_by is None:
        raise not_found()
    await session.execute(
        insert(GlossaryNoticeDismissal)
        .values(
            principal_id=actor_id,
            version_id=version_id,
            created_by=actor_id,
            updated_by=actor_id,
        )
        .on_conflict_do_nothing(
            index_elements=[
                GlossaryNoticeDismissal.principal_id,
                GlossaryNoticeDismissal.version_id,
            ]
        )
    )


__all__ = [
    "DECIDED_STATES",
    "DEFAULT_LIMIT",
    "MAX_CURSOR_CHARS",
    "MAX_LIMIT",
    "NOTICE_DAYS",
    "NoticeItem",
    "NoticePage",
    "OverdueItem",
    "OverduePage",
    "ProposalItem",
    "ProposalPage",
    "decode_mine_cursor",
    "decode_notice_cursor",
    "decode_overdue_cursor",
    "dismiss_notice",
    "encode_mine_cursor",
    "encode_notice_cursor",
    "encode_overdue_cursor",
    "is_owner",
    "my_proposals",
    "notices_clause",
    "overdue_clause",
    "overdue_terms",
    "proposal_notices",
]
