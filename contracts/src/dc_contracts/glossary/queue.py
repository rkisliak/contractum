"""The review queue: the proposals a caller may decide, and the capped count of the nav pill.

**Queue.** A proposal (a version in state ``proposed``) is in the caller's queue when the
caller's ``glossary:approve`` scope covers its term's folder. The caller's own proposals are in it
only where the ``glossary:approve-own`` scope covers the folder too (the Global admin), flagged
``own``; a Data Steward never sees their own proposals here. A proposal that lowers the
classification is listed and flagged ``classification_lowered``, even for a steward who cannot
approve it, because the steward may still reject it. The scopes come from identity
(``accessible_folders``) and trim the rows in SQL (``search.scope_clause``): a caller without
``glossary:approve`` anywhere gets an empty page without a query, never a 403. Oldest first by
``(proposed_at, id)`` in keyset pages with a strict ``p:<microseconds>:<uuid>`` cursor, and no
total.

**Summary.** ``queue_summary`` counts the same set, capped at ``PILL_CAP``:
``SELECT count(*) FROM (SELECT 1 ... LIMIT 100)``. It is a count inside the caller's own approve
scope, never a total of anything else, and it is the only count the glossary answers.

**Review page.** ``proposal_detail`` loads a version (any state: a decided proposal still has a
review page), its term and the version it was classified against (``base_version_id``, None for a
new term). The route checks ``glossary:read`` at the term's folder first. ``capabilities`` says
whether the caller may approve or reject and why approval is blocked, from the permissions identity
holds for the caller at that folder (``Decision.permissions``), never from a role name. They are
hints for the screen: the approve and reject routes check everything again.
"""

from __future__ import annotations

import base64
import re
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from dc_auth.authorizer import AuthorizerUnavailable, FolderScope
from dc_core.problems import ProblemError
from fastapi import Request
from sqlalchemy import ColumnElement, Select, and_, func, literal, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermVersion
from dc_contracts.glossary.service import field_error, load_version, not_found
from dc_contracts.glossary.visibility import unavailable
from dc_contracts.search import scope_clause

APPROVE = "glossary:approve"
APPROVE_OWN = "glossary:approve-own"
APPROVE_DOWNGRADE = "glossary:approve-downgrade"
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
# The nav pill never counts past this: "99+" in the UI, and nothing beyond the cap is read.
PILL_CAP = 100
MAX_CURSOR_CHARS = 128
_CURSOR = "p:"
_UUID_CHARS = 36
# Microseconds since the epoch: no sign, no leading zero, at most 18 digits.
_MICROS = re.compile(r"^(0|[1-9]\d{0,17})$", re.ASCII)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_MICROSECOND = timedelta(microseconds=1)
_EMPTY = FolderScope(all=False)


@dataclass(frozen=True)
class ApproveScopes:
    """Where the caller may approve, and where they may approve their own proposals."""

    approve: FolderScope
    approve_own: FolderScope


@dataclass(frozen=True)
class QueueItem:
    """One proposal in the queue, with the number of the version it changes (None: a new term)."""

    version: GlossaryTermVersion
    folder_id: uuid.UUID
    base_version: str | None
    own: bool


@dataclass(frozen=True)
class QueuePage:
    items: list[QueueItem]
    next_cursor: str | None


async def load_approve_scopes(request: Request) -> ApproveScopes:
    """Ask identity for both scopes; any doubt is 503, never an untrimmed answer."""
    authorizer = request.app.state.authorizer_factory(request)
    principal = request.state.principal
    try:
        approve = await authorizer.accessible_folders(principal, APPROVE)
        # Nobody approves their own proposal where they cannot approve at all.
        own = (
            _EMPTY
            if approve.is_empty
            else await authorizer.accessible_folders(principal, APPROVE_OWN)
        )
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    return ApproveScopes(approve=approve, approve_own=own)


# ---- cursor ---------------------------------------------------------------------------------


def _invalid_cursor() -> ProblemError:
    return field_error("/query/cursor", "cursor is not valid")


def _micros(moment: datetime) -> int:
    return (moment - _EPOCH) // _ONE_MICROSECOND


def encode_queue_cursor(proposed_at: datetime, version_id: uuid.UUID) -> str:
    """The queue cursor: base64url (no padding) of ``p:<microseconds>:<uuid>``."""
    text = f"{_CURSOR}{_micros(proposed_at)}:{version_id}"
    return base64.urlsafe_b64encode(text.encode()).decode("ascii").rstrip("=")


def decode_queue_cursor(raw: str) -> tuple[datetime, uuid.UUID]:
    """Inverse of :func:`encode_queue_cursor`: ``(proposed_at, id)``. Anything else is a 422."""
    try:
        if len(raw) > MAX_CURSOR_CHARS:
            raise ValueError("cursor too long")
        padded = raw + "=" * (-len(raw) % 4)
        text = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True).decode(
            "utf-8", errors="strict"
        )
        if not text.startswith(_CURSOR):
            raise ValueError("not a queue cursor")
        micros_text, sep, id_text = text.removeprefix(_CURSOR).partition(":")
        if not sep or _MICROS.fullmatch(micros_text) is None or len(id_text) != _UUID_CHARS:
            raise ValueError("bad position")
        proposed_at = _EPOCH + timedelta(microseconds=int(micros_text))
        version_id = uuid.UUID(id_text)
        if encode_queue_cursor(proposed_at, version_id) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, OverflowError:
        raise _invalid_cursor() from None
    return proposed_at, version_id


# ---- query ----------------------------------------------------------------------------------


def _term_scope(scope: FolderScope) -> ColumnElement[bool] | None:
    return scope_clause(
        scope, folder_col=GlossaryTerm.folder_id, ancestors_col=GlossaryTerm.ancestor_ids
    )


def queue_clause(scopes: ApproveScopes, actor_id: str) -> ColumnElement[bool] | None:
    """Pending proposals the caller may decide, as SQL; ``None`` when there can be none."""
    approve = _term_scope(scopes.approve)
    if approve is None:
        return None
    others = GlossaryTermVersion.proposed_by != actor_id
    own = _term_scope(scopes.approve_own)
    decidable = others if own is None else or_(others, own)
    return and_(GlossaryTermVersion.state == "proposed", approve, decidable)


def _from_queue[*Ts](stmt: Select[*Ts], clause: ColumnElement[bool]) -> Select[*Ts]:
    return (
        stmt.select_from(GlossaryTermVersion)
        .join(GlossaryTerm, GlossaryTerm.id == GlossaryTermVersion.term_id)
        .where(clause)
    )


async def review_queue(
    session: AsyncSession,
    scopes: ApproveScopes,
    actor_id: str,
    *,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> QueuePage:
    """One page of the caller's queue, oldest first."""
    after = decode_queue_cursor(cursor) if cursor is not None else None
    clause = queue_clause(scopes, actor_id)
    if clause is None:  # no approve scope: an empty page without a query
        return QueuePage(items=[], next_cursor=None)
    base = aliased(GlossaryTermVersion, name="base")
    stmt = _from_queue(
        select(GlossaryTermVersion, GlossaryTerm.folder_id, base.major, base.minor), clause
    ).outerjoin(base, base.id == GlossaryTermVersion.base_version_id)
    if after is not None:
        position = tuple_(GlossaryTermVersion.proposed_at, GlossaryTermVersion.id)
        stmt = stmt.where(position > tuple_(literal(after[0]), literal(after[1])))
    stmt = stmt.order_by(GlossaryTermVersion.proposed_at, GlossaryTermVersion.id)
    # limit + 1: the extra row only says "there is a next page"; it is never returned.
    rows = (await session.execute(stmt.limit(limit + 1))).all()
    page = rows[:limit]
    items = [
        QueueItem(
            version=row.GlossaryTermVersion,
            folder_id=row.folder_id,
            base_version=f"{row.major}.{row.minor}" if row.major is not None else None,
            own=row.GlossaryTermVersion.proposed_by == actor_id,
        )
        for row in page
    ]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1].GlossaryTermVersion
        next_cursor = encode_queue_cursor(last.proposed_at, last.id)
    return QueuePage(items=items, next_cursor=next_cursor)


async def queue_summary(session: AsyncSession, scopes: ApproveScopes, actor_id: str) -> int:
    """How many proposals wait in the caller's queue, 0 to ``PILL_CAP``."""
    clause = queue_clause(scopes, actor_id)
    if clause is None:
        return 0
    capped = _from_queue(select(literal(1)), clause).limit(PILL_CAP).subquery("capped")
    counted = await session.execute(select(func.count()).select_from(capped))
    return int(counted.scalar_one())


# ---- review page ----------------------------------------------------------------------------

ApproveBlockedReason = Literal["own", "downgrade"]


@dataclass(frozen=True)
class Capabilities:
    """What the caller may do with a proposal, and why approval is blocked (None: it is not, or
    the caller may not decide here at all)."""

    can_approve: bool
    can_reject: bool
    approve_blocked_reason: ApproveBlockedReason | None


def capabilities(
    version: GlossaryTermVersion, actor_id: str, permissions: Collection[str]
) -> Capabilities:
    """The approve and reject rules of ``service.approve_proposal`` and ``reject_proposal``.

    Only a pending proposal can be decided, and only with ``glossary:approve``. Deciding one's own
    proposal needs ``glossary:approve-own`` (both approve and reject); approving a lowered
    classification needs ``glossary:approve-downgrade`` (rejecting it does not).
    """
    if version.state != "proposed" or APPROVE not in permissions:
        return Capabilities(can_approve=False, can_reject=False, approve_blocked_reason=None)
    if version.proposed_by == actor_id and APPROVE_OWN not in permissions:
        return Capabilities(can_approve=False, can_reject=False, approve_blocked_reason="own")
    if version.classification_lowered and APPROVE_DOWNGRADE not in permissions:
        return Capabilities(can_approve=False, can_reject=True, approve_blocked_reason="downgrade")
    return Capabilities(can_approve=True, can_reject=True, approve_blocked_reason=None)


async def proposal_detail(
    session: AsyncSession, version_id: uuid.UUID
) -> tuple[GlossaryTerm, GlossaryTermVersion, GlossaryTermVersion | None]:
    """The version, its term and the version it changes (None for a new term).

    An unknown id is the uniform 404; the caller checks the read scope before answering.
    """
    row = (
        await session.execute(
            select(GlossaryTermVersion, GlossaryTerm)
            .join(GlossaryTerm, GlossaryTerm.id == GlossaryTermVersion.term_id)
            .where(GlossaryTermVersion.id == version_id)
        )
    ).one_or_none()
    if row is None:
        raise not_found()
    version, term = row
    return term, version, await load_version(session, version.base_version_id)


__all__ = [
    "APPROVE",
    "APPROVE_DOWNGRADE",
    "APPROVE_OWN",
    "DEFAULT_LIMIT",
    "MAX_CURSOR_CHARS",
    "MAX_LIMIT",
    "PILL_CAP",
    "ApproveScopes",
    "QueueItem",
    "ApproveBlockedReason",
    "Capabilities",
    "QueuePage",
    "decode_queue_cursor",
    "encode_queue_cursor",
    "capabilities",
    "load_approve_scopes",
    "proposal_detail",
    "queue_clause",
    "queue_summary",
    "review_queue",
]
