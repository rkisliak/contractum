"""Glossary term service: propose, approve and the stable version address.

A term is proposed in a folder (state ``proposed``, one version with the provisional number 1.0)
and approved by a second person: a Data Steward of the folder, or a Global admin, who alone may
approve their own proposal (``glossary:approve-own``) and whose self-approval is flagged on the
version row and in the event. The first approved version is always 1.0; the term then carries a
review-by date, 12 months after the approval unless the approver chose another.

``/api/v1/glossary/terms/<id>/versions/<major>`` is the stable address later written into
contracts: ``<major>`` resolves to the newest approved or superseded minor of that major, and
``<major>.<minor>`` to exactly that version. Nothing else resolves.

Every write goes through the caller's ``UnitOfWork`` and records exactly one event whose snapshots
come from the models' ``__audit_fields__`` (never the meaning, examples, synonyms or allowed
values). Writes lock the term row first (``locked_term``), so two approvers serialise and the
second one sees the decision of the first. ``folder_id``, ``ancestor_ids`` and ``organization_id``
come only from identity's folder facts.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Annotated, Any, Protocol, runtime_checkable

from dc_auth.authorizer import AuthorizerUnavailable, FolderFacts
from dc_auth.authz_wire import PrincipalRef
from dc_auth.principal import Principal
from dc_core.app import read_session
from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork
from dc_odcs.terms import name_initial, normalise_name
from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.events import TERM_AGGREGATE, TERM_PROPOSED, VERSION_APPROVED
from dc_contracts.glossary.keys import rebuild_term_keys
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermVersion
from dc_contracts.glossary.visibility import unavailable

API_PREFIX = "/api/v1/glossary"
# Default time until a term's next review (months after the approval).
DEFAULT_REVIEW_MONTHS = 12
# Versions that a stable address may resolve to.
RELEASED_VERSION_STATES = ("approved", "superseded")
# "<major>" or "<major>.<minor>", canonical (no sign, no leading zero), each at most 9 digits so
# the value always fits the 32-bit columns.
_VERSION_REF = re.compile(r"^([1-9][0-9]{0,8})(?:\.(0|[1-9][0-9]{0,8}))?$")


def not_found() -> ProblemError:
    """The one 404 for an unknown term or version and for one the caller may not read."""
    return ProblemError(404, "not-found", "Not Found", "The resource was not found.")


def field_error(pointer: str, detail: str) -> ProblemError:
    """A 422 on one request field; ``detail`` is a fixed text, never the submitted value."""
    return ProblemError(
        422,
        "validation-error",
        "Unprocessable Content",
        "The request failed validation.",
        errors=[{"pointer": pointer, "detail": detail}],
    )


def stable_url(term_id: uuid.UUID, major: int) -> str:
    """The address a contract keeps for a term version: newest approved minor of ``major``."""
    return f"{API_PREFIX}/terms/{term_id}/versions/{major}"


async def term_folder(
    term_id: uuid.UUID, session: Annotated[AsyncSession, Depends(read_session)]
) -> uuid.UUID:
    """Route target resolver: the folder that holds the term (unknown id -> the same 404)."""
    folder_id = (
        await session.execute(select(GlossaryTerm.folder_id).where(GlossaryTerm.id == term_id))
    ).scalar_one_or_none()
    if folder_id is None:
        raise not_found()
    return folder_id


async def proposal_folder(
    version_id: uuid.UUID, session: Annotated[AsyncSession, Depends(read_session)]
) -> uuid.UUID:
    """Route target resolver: the folder of the term a version belongs to (unknown -> 404)."""
    folder_id = (
        await session.execute(
            select(GlossaryTerm.folder_id)
            .join(GlossaryTermVersion, GlossaryTermVersion.term_id == GlossaryTerm.id)
            .where(GlossaryTermVersion.id == version_id)
        )
    ).scalar_one_or_none()
    if folder_id is None:
        raise not_found()
    return folder_id


async def locked_term(session: AsyncSession, term_id: uuid.UUID) -> GlossaryTerm:
    """The term row under ``SELECT ... FOR UPDATE`` (serialises writers); 404 when unknown."""
    term = (
        await session.execute(
            select(GlossaryTerm)
            .where(GlossaryTerm.id == term_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if term is None:
        raise not_found()
    return term


def term_snapshot(term: GlossaryTerm) -> dict[str, Any]:
    """Allow-listed audit view of a term (names are at most 200 characters by CHECK)."""
    return UnitOfWork.snapshot(term)


def version_snapshot(version: GlossaryTermVersion) -> dict[str, Any]:
    """Allow-listed audit view of a version: never its meaning, examples, synonyms or values."""
    return UnitOfWork.snapshot(version)


@dataclass(frozen=True)
class TermContent:
    """The content of one term version, exactly as it is stored and hashed."""

    name: str
    meaning: str
    logical_type: str
    classification: str
    pii: bool
    owner_type: str
    owner_id: str
    format: str | None = None
    unit: str | None = None
    synonyms: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()
    allowed_values: tuple[str, ...] = ()
    related_term_ids: tuple[uuid.UUID, ...] = field(default=())

    def digest(self) -> str:
        """SHA-256 of the canonical JSON of the content (sorted keys, no spaces, UTF-8)."""
        canonical = asdict(self)
        canonical["related_term_ids"] = [str(i) for i in self.related_term_ids]
        encoded = json.dumps(
            canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        return hashlib.sha256(encoded).hexdigest()


@runtime_checkable
class OwnerDirectory(Protocol):
    """What the owner check needs from the authorizer (``RemoteAuthorizer.known_principals``)."""

    async def known_principals(
        self, principal: Principal, refs: Sequence[PrincipalRef]
    ) -> frozenset[PrincipalRef]: ...


async def check_owner(directory: object, principal: Principal, owner: PrincipalRef) -> None:
    """The owner must name a live user or group: 422 on ``/body/owner`` otherwise.

    The caller naming themself needs no question (their token was just verified). Any other owner
    is confirmed by identity; an identity outage is 503, so an owner is never stored from a guess.
    """
    if owner.type == "user" and principal.type == "user" and owner.id == principal.id:
        return
    if not isinstance(directory, OwnerDirectory):
        raise unavailable()
    try:
        known = await directory.known_principals(principal, [owner])
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    if owner not in known:
        raise field_error("/body/owner", "The owner is not a known user or group.")


def name_key_of(name: str) -> str:
    """The normalised key of a term name; a name with no letter or number is a 422."""
    key = normalise_name(name)
    if not key:
        raise field_error("/body/name", "The name must contain a letter or a number.")
    return key


async def propose_term(
    uow: UnitOfWork, facts: FolderFacts, content: TermContent, *, actor_id: str
) -> tuple[GlossaryTerm, GlossaryTermVersion]:
    """Insert a new term with its first proposal (1.0, provisional); one ``proposed`` event.

    The caller authorised ``glossary:propose`` at the folder, refused an archived folder and
    checked the owner first.
    """
    session = uow.session
    name_key = name_key_of(content.name)
    term = GlossaryTerm(
        folder_id=facts.id,
        ancestor_ids=list(facts.ancestor_ids),
        organization_id=facts.organization_id,  # None at ROOT, which has no organization
        state="proposed",
        name=content.name,
        name_key=name_key,
        initial=name_initial(content.name),
    )
    session.add(term)
    await session.flush()
    version = GlossaryTermVersion(
        term_id=term.id,
        name=content.name,
        meaning=content.meaning,
        logical_type=content.logical_type,
        format=content.format,
        unit=content.unit,
        classification=content.classification,
        pii=content.pii,
        owner_type=content.owner_type,
        owner_id=content.owner_id,
        synonyms=list(content.synonyms),
        examples=list(content.examples),
        allowed_values=list(content.allowed_values),
        related_term_ids=list(content.related_term_ids),
        major=1,
        minor=0,
        state="proposed",
        content_sha256=content.digest(),
        change_type="new",
        computed_change="new",
        proposed_by=actor_id,
    )
    session.add(version)
    await session.flush()
    term.latest_version_id = version.id
    await session.flush()
    # A never-approved term is found by its proposal's name and synonyms.
    await rebuild_term_keys(session, term)
    await session.refresh(term)
    await session.refresh(version)
    uow.audit(
        TERM_PROPOSED,
        TERM_AGGREGATE,
        term.id,
        before=None,
        after={**term_snapshot(term), "version": version_snapshot(version)},
        scope_path=facts.ancestor_ids,
    )
    return term, version


def add_months(day: date, months: int) -> date:
    """``day`` moved by whole months, clamped to the last day of the month (29 Feb -> 28 Feb)."""
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def utc_today() -> date:
    return datetime.now(UTC).date()


def review_date(chosen: date | None, today: date) -> date:
    """The approver's date, or 12 months from today; a date before today is a 422."""
    if chosen is None:
        return add_months(today, DEFAULT_REVIEW_MONTHS)
    if chosen < today:
        raise field_error("/body/review_by", "The review date must not be in the past.")
    return chosen


def proposal_decided() -> ProblemError:
    return ProblemError(
        409,
        "term-proposal-decided",
        "Conflict",
        "This proposal was already decided or withdrawn.",
    )


def self_approval_refused() -> ProblemError:
    return ProblemError(
        403,
        "self-approval-refused",
        "Forbidden",
        "You cannot approve your own proposal. Ask another data steward.",
    )


async def approve_proposal(
    uow: UnitOfWork,
    version_id: uuid.UUID,
    *,
    actor_id: str,
    may_approve_own: bool,
    review_by: date | None,
    today: date,
) -> tuple[GlossaryTerm, GlossaryTermVersion]:
    """Approve a pending proposal; one ``version_approved`` event with the flags.

    Order: lock the term, re-read the version under the lock (409 when it is no longer pending),
    the four-eyes rule (403 unless ``may_approve_own``, which flags the approval), the review date,
    then the write. The first approval makes the version 1.0 and the term approved; an earlier
    approved head becomes superseded.
    """
    session = uow.session
    term_id = (
        await session.execute(
            select(GlossaryTermVersion.term_id).where(GlossaryTermVersion.id == version_id)
        )
    ).scalar_one_or_none()
    if term_id is None:
        raise not_found()
    term = await locked_term(session, term_id)
    version = (
        await session.execute(
            select(GlossaryTermVersion)
            .where(GlossaryTermVersion.id == version_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    if version.state != "proposed":
        raise proposal_decided()
    self_approved = version.proposed_by == actor_id
    if self_approved and not may_approve_own:
        raise self_approval_refused()
    next_review = review_date(review_by, today)

    before = term_snapshot(term)
    previous_id = term.current_version_id
    if previous_id is None:
        version.major, version.minor = 1, 0
    else:
        previous = (
            await session.execute(
                select(GlossaryTermVersion)
                .where(GlossaryTermVersion.id == previous_id)
                .with_for_update()
            )
        ).scalar_one()
        previous.state = "superseded"
    version.state = "approved"
    version.decided_by = actor_id
    version.decided_at = func.now()
    version.self_approved = self_approved
    term.state = "approved"
    term.current_version_id = version.id
    term.review_by = next_review
    term.name = version.name
    term.name_key = name_key_of(version.name)
    term.initial = name_initial(version.name)
    await session.flush()
    # Search now finds the term by the approved version's name and synonyms.
    await rebuild_term_keys(session, term)
    await session.refresh(term)
    await session.refresh(version)
    uow.audit(
        VERSION_APPROVED,
        TERM_AGGREGATE,
        term.id,
        before=before,
        after={**term_snapshot(term), "version": version_snapshot(version)},
        scope_path=term.ancestor_ids,
    )
    return term, version


def parse_version_ref(ref: str) -> tuple[int, int | None] | None:
    """``"<major>"`` -> (major, None), ``"<major>.<minor>"`` -> (major, minor), else None."""
    match = _VERSION_REF.fullmatch(ref)
    if match is None:
        return None
    major, minor = match.groups()
    return int(major), None if minor is None else int(minor)


async def resolve_version_ref(
    session: AsyncSession, term_id: uuid.UUID, ref: str
) -> GlossaryTermVersion | None:
    """The released version a ref names: newest minor of a major, or the exact major.minor."""
    parsed = parse_version_ref(ref)
    if parsed is None:
        return None
    major, minor = parsed
    stmt = select(GlossaryTermVersion).where(
        GlossaryTermVersion.term_id == term_id,
        GlossaryTermVersion.state.in_(RELEASED_VERSION_STATES),
        GlossaryTermVersion.major == major,
    )
    if minor is not None:
        stmt = stmt.where(GlossaryTermVersion.minor == minor)
    stmt = stmt.order_by(GlossaryTermVersion.minor.desc()).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none()


async def load_version(
    session: AsyncSession, version_id: uuid.UUID | None
) -> GlossaryTermVersion | None:
    if version_id is None:
        return None
    return (
        await session.execute(
            select(GlossaryTermVersion).where(GlossaryTermVersion.id == version_id)
        )
    ).scalar_one_or_none()
