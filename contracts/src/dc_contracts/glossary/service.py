"""Glossary term service: propose, change, approve and the stable version address.

A term is proposed in a folder (state ``proposed``, one version with the provisional number 1.0)
and approved by a second person: a Data Steward of the folder, or a Global admin, who alone may
approve their own proposal (``glossary:approve-own``) and whose self-approval is flagged on the
version row and in the event. The first approved version is always 1.0; the term then carries a
review-by date, 12 months after the approval unless the approver chose another.

An approved term changes only through a change proposal: a new version the server classifies
(``glossary.compat``) as minor or breaking against the current approved version, with a
provisional number. A term has at most one pending proposal. The approver may raise a minor change
to breaking but never lower a breaking one; the final number is computed under the term lock from
the current approved version. A proposal that lowers the classification (a lower level, or PII yes
to no) is flagged, and only a holder of ``glossary:approve-downgrade`` (the Global admin) approves
it.

A pending proposal ends in one decision: approved, rejected with a reason by an approver (the
reason stays on the version row, never in the event), or withdrawn by its proposer. A rejected or
withdrawn never-approved term can be proposed again on the same term id. An approved term is never
deleted: it can only be deprecated (terminal), optionally naming an approved successor; it keeps
answering at its stable address and no longer reserves its name or synonyms.

One folder chain (a folder, every folder above it and every folder below it) never holds two
approved terms with the same normalised name or synonym (``glossary.matcher``); sibling folders may
reuse a name. Approval checks the whole chain, whatever the approver may see, under a lock per
name key; the 409 ``term-name-taken`` names the conflicting term only when the approver may see
it. A proposal, a change (a rename included) and a term proposed again are checked against the
approved terms the proposer may see, so a hidden conflict is reported only at approval.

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
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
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
from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.abbreviations import (
    organization_abbreviations,
    share_organization_list,
)
from dc_contracts.glossary.compat import (
    ChangeType,
    Classification,
    NoChange,
    classify,
    is_at_least,
    next_number,
)
from dc_contracts.glossary.events import (
    PROPOSAL_WITHDRAWN,
    REVIEW_CONFIRMED,
    TERM_AGGREGATE,
    TERM_DEPRECATED,
    TERM_PROPOSED,
    VERSION_APPROVED,
    VERSION_PROPOSED,
    VERSION_REJECTED,
)
from dc_contracts.glossary.keys import rebuild_term_keys
from dc_contracts.glossary.matcher import (
    ConflictingTerm,
    chain_conflicts,
    lock_name_keys,
    meaning_keys,
)
from dc_contracts.glossary.models import (
    UNIQUE_PENDING_PROPOSAL_INDEX,
    GlossaryTerm,
    GlossaryTermVersion,
)
from dc_contracts.glossary.visibility import (
    TermScopes,
    is_term_visible,
    sees_published_in,
    unavailable,
)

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


NAME_TAKEN_ADVICE = "Choose another name, or propose a change to that term."


def name_taken(conflict: ConflictingTerm | None) -> ProblemError:
    """409 ``term-name-taken``: named when the caller may see the conflict, generic otherwise.

    Status, slug and title never change, and the submitted name is never echoed. A named answer
    adds the conflicting term's id, name and folder in ``conflicting_term``.
    """
    if conflict is None:
        return ProblemError(
            409,
            "term-name-taken",
            "Conflict",
            "An approved term in the same folder chain already uses this name or one of these "
            f"synonyms. {NAME_TAKEN_ADVICE}",
        )
    return ProblemError(
        409,
        "term-name-taken",
        "Conflict",
        f'The approved term "{conflict.name}" in the same folder chain already uses this name or '
        f"one of these synonyms. {NAME_TAKEN_ADVICE}",
        conflicting_term={
            "id": str(conflict.id),
            "name": conflict.name,
            "folder_id": str(conflict.folder_id),
        },
    )


class NameTakenError(Exception):
    """Approval found approved terms in the chain holding one of the keys.

    Raised under the term lock; the route rolls the unit back (releasing the lock) and only then
    asks identity which conflict the approver may see, to word the 409 (``name_taken``).
    """

    def __init__(self, conflicts: Sequence[ConflictingTerm]) -> None:
        super().__init__("term-name-taken")
        self.conflicts = tuple(conflicts)


def first_visible(
    conflicts: Sequence[ConflictingTerm], scopes: TermScopes
) -> ConflictingTerm | None:
    """The first conflicting term the caller may see (conflicts are approved terms)."""
    for conflict in conflicts:
        if sees_published_in(conflict.folder_id, conflict.ancestor_ids, scopes):
            return conflict
    return None


async def refuse_visible_name_conflict(
    session: AsyncSession,
    *,
    folder_id: uuid.UUID,
    ancestor_ids: Sequence[uuid.UUID],
    content: TermContent,
    exclude_term_id: uuid.UUID | None,
    load_scopes: Callable[[], Awaitable[TermScopes]],
) -> None:
    """The proposal-time name check: the named 409 for a conflict the proposer may see.

    Runs before any lock. Identity is asked for the proposer's scopes only when the chain holds a
    conflict; a conflict the proposer may not see is left to the approval, which refuses it.
    """
    keys = meaning_keys(content.name, content.synonyms)
    conflicts = await chain_conflicts(
        session, folder_id, ancestor_ids, keys, exclude_term_id=exclude_term_id
    )
    if not conflicts:
        return
    visible = first_visible(conflicts, await load_scopes())
    if visible is not None:
        raise name_taken(visible)


RELATED_TERM_REFUSED = "Each related term must be another approved term you can see."


async def check_related_terms(
    session: AsyncSession,
    related_ids: Sequence[uuid.UUID],
    *,
    term_id: uuid.UUID | None,
    load_scopes: Callable[[], Awaitable[TermScopes]],
) -> None:
    """Every related term must be another approved term the proposer may see.

    An unknown id, a hidden term, a term that is not approved and the term itself all answer the
    same 422 at ``/body/related_term_ids``, so the answer never tells a hidden term from a
    missing one. The proposer's scopes are read for every non-empty list, before any lock.
    """
    if not related_ids:
        return
    scopes = await load_scopes()
    rows = (
        await session.execute(select(GlossaryTerm).where(GlossaryTerm.id.in_(set(related_ids))))
    ).scalars()
    found = {row.id: row for row in rows}
    for related_id in related_ids:
        related = found.get(related_id)
        if (
            related_id == term_id
            or related is None
            or related.state != "approved"
            or not is_term_visible(related, scopes)
        ):
            raise field_error("/body/related_term_ids", RELATED_TERM_REFUSED)


async def visible_related_terms(
    session: AsyncSession, related_ids: Sequence[uuid.UUID], scopes: TermScopes
) -> list[GlossaryTerm]:
    """The related terms the caller may see, in the stored order; hidden ones are left out."""
    if not related_ids:
        return []
    rows = (
        await session.execute(select(GlossaryTerm).where(GlossaryTerm.id.in_(set(related_ids))))
    ).scalars()
    found = {row.id: row for row in rows}
    return [
        found[related_id]
        for related_id in related_ids
        if related_id in found and is_term_visible(found[related_id], scopes)
    ]


async def insert_proposed_term(
    session: AsyncSession,
    facts: FolderFacts,
    content: TermContent,
    *,
    actor_id: str,
    import_id: uuid.UUID | None = None,
) -> tuple[GlossaryTerm, GlossaryTermVersion]:
    """Insert a new term with its first proposal (1.0, provisional) and its search keys.

    Records no event: ``propose_term`` adds the term's own, a bulk import one summary event for
    all its terms (``import_id`` marks each version).
    """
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
    version = _new_version(
        term.id,
        content,
        actor_id=actor_id,
        major=1,
        minor=0,
        change_type="new",
        computed_change="new",
        import_id=import_id,
    )
    session.add(version)
    await session.flush()
    term.latest_version_id = version.id
    await session.flush()
    # A never-approved term is found by its proposal's name and synonyms. A new term holds no
    # row lock a list change waits for, so it reads its Organization's list under the list's
    # shared lock.
    await share_organization_list(session, term.organization_id)
    abbreviations = await organization_abbreviations(session, term.organization_id)
    await rebuild_term_keys(session, term, abbreviations)
    return term, version


async def propose_term(
    uow: UnitOfWork, facts: FolderFacts, content: TermContent, *, actor_id: str
) -> tuple[GlossaryTerm, GlossaryTermVersion]:
    """Insert a new term with its first proposal (1.0, provisional); one ``proposed`` event.

    The caller authorised ``glossary:propose`` at the folder, refused an archived folder and
    checked the owner first.
    """
    session = uow.session
    term, version = await insert_proposed_term(session, facts, content, actor_id=actor_id)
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


def term_has_pending_proposal() -> ProblemError:
    return ProblemError(
        409,
        "term-has-pending-proposal",
        "Conflict",
        "The term already has an open proposal. Wait for its decision or withdraw it.",
    )


def term_deprecated() -> ProblemError:
    return ProblemError(409, "term-deprecated", "Conflict", "A deprecated term cannot change.")


def term_not_approved() -> ProblemError:
    return ProblemError(409, "term-not-approved", "Conflict", "This action needs an approved term.")


def map_glossary_integrity_error(exc: IntegrityError) -> ProblemError | None:
    """409 ``term-has-pending-proposal`` for the pending-proposal index, by constraint name."""
    constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
    if constraint == UNIQUE_PENDING_PROPOSAL_INDEX:
        return term_has_pending_proposal()
    return None


@dataclass(frozen=True)
class ChangePlan:
    """What a change proposal would be: its base, the server's verdict and provisional number."""

    base: GlossaryTermVersion
    classification: Classification
    major: int
    minor: int

    @property
    def version(self) -> str:
        return f"{self.major}.{self.minor}"


async def has_pending_proposal(session: AsyncSession, term_id: uuid.UUID) -> bool:
    return bool(
        (
            await session.execute(
                select(
                    exists().where(
                        GlossaryTermVersion.term_id == term_id,
                        GlossaryTermVersion.state == "proposed",
                    )
                )
            )
        ).scalar_one()
    )


async def plan_change(
    session: AsyncSession, term: GlossaryTerm, content: TermContent
) -> ChangePlan:
    """Check that ``term`` takes a change proposal and classify ``content`` against its head.

    A deprecated term is 409 ``term-deprecated``; a term with a pending proposal (a never-approved
    one included) is 409 ``term-has-pending-proposal``; any other term that is not approved is 409
    ``term-not-approved`` (a rejected or withdrawn never-approved term is proposed again through
    ``propose_again`` instead, never classified). Content equal to the current approved version
    is a 422: a proposal must change something. Writes nothing, so the change check uses it as
    it is.
    """
    name_key_of(content.name)
    if term.state == "deprecated":
        raise term_deprecated()
    if await has_pending_proposal(session, term.id):
        raise term_has_pending_proposal()
    base = await load_version(session, term.current_version_id)
    if term.state != "approved" or base is None:
        raise term_not_approved()
    try:
        classification = classify(base, content)
    except NoChange as exc:
        raise field_error("/body", "The proposal changes nothing in the approved version.") from exc
    major, minor = next_number(base.major, base.minor, classification.change)
    return ChangePlan(base=base, classification=classification, major=major, minor=minor)


def _new_version(
    term_id: uuid.UUID, content: TermContent, *, actor_id: str, **decision: Any
) -> GlossaryTermVersion:
    """A pending version row with ``content``; ``decision`` sets the number and change columns."""
    return GlossaryTermVersion(
        term_id=term_id,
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
        state="proposed",
        content_sha256=content.digest(),
        proposed_by=actor_id,
        **decision,
    )


async def _flush_proposal(session: AsyncSession) -> None:
    """Flush a new proposal; the pending-proposal index answers 409 like the locked check.

    No SAVEPOINT (see repo.create_contract): a mapped 409 aborts the unit of work.
    """
    try:
        await session.flush()
    except IntegrityError as exc:
        mapped = map_glossary_integrity_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise


def can_propose_again(term: GlossaryTerm) -> bool:
    """A never-approved term whose proposal was rejected or withdrawn takes a new proposal."""
    return term.state in ("rejected", "withdrawn") and term.current_version_id is None


async def propose_again(
    uow: UnitOfWork, term: GlossaryTerm, content: TermContent, *, actor_id: str
) -> GlossaryTermVersion:
    """Propose a rejected or withdrawn never-approved term again, on the same term id.

    The caller holds the term lock. The new version is a new-term proposal (provisional 1.0); the
    term is ``proposed`` again and found by the new proposal's name and synonyms. One
    ``proposed`` event, with the term's state before.
    """
    session = uow.session
    name_key = name_key_of(content.name)
    before = term_snapshot(term)
    version = _new_version(
        term.id,
        content,
        actor_id=actor_id,
        major=1,
        minor=0,
        change_type="new",
        computed_change="new",
    )
    session.add(version)
    await _flush_proposal(session)
    term.state = "proposed"
    term.latest_version_id = version.id
    term.name = content.name
    term.name_key = name_key
    term.initial = name_initial(content.name)
    await session.flush()
    # The term's row lock keeps a change of its Organization's list waiting (or makes this wait).
    abbreviations = await organization_abbreviations(session, term.organization_id)
    await rebuild_term_keys(session, term, abbreviations)
    await session.refresh(term)
    await session.refresh(version)
    uow.audit(
        TERM_PROPOSED,
        TERM_AGGREGATE,
        term.id,
        before=before,
        after={**term_snapshot(term), "version": version_snapshot(version)},
        scope_path=term.ancestor_ids,
    )
    return version


async def precheck_change(session: AsyncSession, term_id: uuid.UUID, content: TermContent) -> None:
    """The state checks of ``propose_change``, read without a lock, so they answer first.

    A term proposed again needs none; any other term runs ``plan_change`` (deprecated, pending,
    not approved, no change). ``propose_change`` repeats them under the term lock.
    """
    term = (
        await session.execute(select(GlossaryTerm).where(GlossaryTerm.id == term_id))
    ).scalar_one_or_none()
    if term is None:
        raise not_found()
    if not can_propose_again(term):
        await plan_change(session, term, content)


async def keep_hidden_related(
    session: AsyncSession,
    term: GlossaryTerm,
    content: TermContent,
    is_visible: Callable[[GlossaryTerm], bool],
) -> TermContent:
    """``content`` with the related ids of the term's head that the proposer cannot see.

    The proposer never learns those ids (no answer names them), so a change cannot send them
    back: leaving them out is not a removal. They follow the ids the proposer sent. The head is
    the approved version, else the newest one (a term proposed again).
    """
    head = await load_version(session, term.current_version_id or term.latest_version_id)
    if head is None or not head.related_term_ids:
        return content
    shown = {
        related.id
        for related in (
            await session.execute(
                select(GlossaryTerm).where(GlossaryTerm.id.in_(set(head.related_term_ids)))
            )
        ).scalars()
        if is_visible(related)
    }
    hidden = tuple(
        i for i in head.related_term_ids if i not in shown and i not in content.related_term_ids
    )
    if not hidden:
        return content
    return replace(content, related_term_ids=(*content.related_term_ids, *hidden))


async def propose_change(
    uow: UnitOfWork,
    term_id: uuid.UUID,
    content: TermContent,
    *,
    actor_id: str,
    is_visible: Callable[[GlossaryTerm], bool],
) -> tuple[GlossaryTerm, GlossaryTermVersion | None, GlossaryTermVersion]:
    """Propose a change to an approved term, or propose a never-approved term again.

    Locks the term first, so the one-pending-proposal check and the insert cannot interleave with
    another proposer (the partial unique index is the backstop, mapped to the same 409). Returns
    the term, its current approved version (None for a term proposed again) and the new proposal.
    A change records one ``version_proposed`` event naming the changed fields, never their values;
    a term proposed again records ``proposed`` (``propose_again``).
    """
    session = uow.session
    term = await locked_term(session, term_id)
    content = await keep_hidden_related(session, term, content, is_visible)
    if can_propose_again(term):
        return term, None, await propose_again(uow, term, content, actor_id=actor_id)
    plan = await plan_change(session, term, content)
    verdict = plan.classification
    before = term_snapshot(term)
    version = _new_version(
        term.id,
        content,
        actor_id=actor_id,
        major=plan.major,
        minor=plan.minor,
        base_version_id=plan.base.id,
        change_type=verdict.change,
        computed_change=verdict.change,
        reason_codes=list(verdict.reason_codes),
        classification_lowered=verdict.lowered,
    )
    session.add(version)
    await _flush_proposal(session)
    term.latest_version_id = version.id
    await session.flush()
    await session.refresh(term)
    await session.refresh(version)
    uow.audit(
        VERSION_PROPOSED,
        TERM_AGGREGATE,
        term.id,
        before=before,
        after={
            **term_snapshot(term),
            "version": version_snapshot(version),
            "changed_fields": list(verdict.changed_fields),
        },
        scope_path=term.ancestor_ids,
    )
    return term, plan.base, version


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


def classification_downgrade_refused() -> ProblemError:
    return ProblemError(
        403,
        "classification-downgrade-refused",
        "Forbidden",
        "Only a Global admin may approve a lower classification or the removal of the PII flag.",
    )


def change_type_too_low() -> ProblemError:
    return ProblemError(
        422,
        "change-type-too-low",
        "Unprocessable Content",
        "The chosen change type is lower than the change needs. A breaking change cannot be a "
        "minor one.",
    )


def chosen_change(version: GlossaryTermVersion, change_type: ChangeType | None) -> ChangeType:
    """The approver's change type: the server's floor by default, raised but never lowered.

    A new term has no change type to choose (422 at ``/body/change_type``).
    """
    if version.computed_change == "new":
        if change_type is not None:
            raise field_error("/body/change_type", "A new term has no change type.")
        return "minor"  # never read: a first approval is always 1.0
    floor: ChangeType = "breaking" if version.computed_change == "breaking" else "minor"
    if change_type is None:
        return floor
    if not is_at_least(change_type, floor):
        raise change_type_too_low()
    return change_type


async def locked_proposal(
    session: AsyncSession, version_id: uuid.UUID
) -> tuple[GlossaryTerm, GlossaryTermVersion]:
    """The term (locked first) and its pending version, re-read under the lock.

    Every decision (approve, reject, withdraw) starts here, so two decisions on one proposal
    serialise on the term row and the second one sees the first: 409 ``term-proposal-decided``.
    """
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
    return term, version


async def approve_proposal(
    uow: UnitOfWork,
    version_id: uuid.UUID,
    *,
    actor_id: str,
    may_approve_own: bool,
    may_approve_downgrade: bool,
    change_type: ChangeType | None = None,
    review_by: date | None,
    today: date,
) -> tuple[GlossaryTerm, GlossaryTermVersion]:
    """Approve a pending proposal; one ``version_approved`` event with the flags.

    Order: lock the term, re-read the version under the lock (409 when it is no longer pending),
    the four-eyes rule (403 unless ``may_approve_own``, which flags the approval), the downgrade
    rule (a ``classification_lowered`` proposal needs ``may_approve_downgrade``, else 403), the
    change type (never below the server's floor, else 422), the review date, the name check over
    the whole folder chain (``NameTakenError``, worded by the route as 409 ``term-name-taken``),
    then the write. The
    first approval makes the version 1.0 and the term approved; a change proposal gets the number
    after the current approved version (``x.y+1`` minor, ``x+1.0`` breaking), which becomes
    superseded.
    """
    session = uow.session
    term, version = await locked_proposal(session, version_id)
    self_approved = version.proposed_by == actor_id
    if self_approved and not may_approve_own:
        raise self_approval_refused()
    if version.classification_lowered and not may_approve_downgrade:
        raise classification_downgrade_refused()
    change = chosen_change(version, change_type)
    next_review = review_date(review_by, today)
    # One chain holds one approved term per name or synonym. The key locks make two approvals
    # that share a key run one after the other, so the second one sees the first one's rows.
    keys = meaning_keys(version.name, version.synonyms)
    await lock_name_keys(session, keys)
    conflicts = await chain_conflicts(
        session, term.folder_id, term.ancestor_ids, keys, exclude_term_id=term.id
    )
    if conflicts:
        raise NameTakenError(conflicts)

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
        version.major, version.minor = next_number(previous.major, previous.minor, change)
        version.change_type = change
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
    # Search now finds the term by the approved version's name and synonyms. The term's row lock
    # keeps a change of its Organization's list waiting (or makes this wait).
    abbreviations = await organization_abbreviations(session, term.organization_id)
    await rebuild_term_keys(session, term, abbreviations)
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


def self_rejection_refused() -> ProblemError:
    return ProblemError(
        403,
        "self-approval-refused",
        "Forbidden",
        "You cannot reject your own proposal. Withdraw it, or ask another data steward.",
    )


def proposal_not_yours() -> ProblemError:
    return ProblemError(
        403,
        "proposal-not-yours",
        "Forbidden",
        "Only the person who made a proposal may withdraw it.",
    )


async def _end_proposal(
    uow: UnitOfWork,
    term: GlossaryTerm,
    version: GlossaryTermVersion,
    state: str,
    action: str,
    **decision: Any,
) -> None:
    """Move a pending version to ``state`` and record ``action``.

    A never-approved term follows its only proposal (rejected or withdrawn) and can be proposed
    again; an approved term stays approved and its pending slot is free again.
    """
    session = uow.session
    before = term_snapshot(term)
    version.state = state
    for column, value in decision.items():
        setattr(version, column, value)
    if term.current_version_id is None:
        term.state = state
    await session.flush()
    await session.refresh(term)
    await session.refresh(version)
    uow.audit(
        action,
        TERM_AGGREGATE,
        term.id,
        before=before,
        after={**term_snapshot(term), "version": version_snapshot(version)},
        scope_path=term.ancestor_ids,
    )


async def reject_proposal(
    uow: UnitOfWork,
    version_id: uuid.UUID,
    *,
    actor_id: str,
    may_decide_own: bool,
    reason: str,
) -> tuple[GlossaryTerm, GlossaryTermVersion]:
    """Reject a pending proposal with a reason; one ``version_rejected`` event.

    The same lock and order as ``approve_proposal``: 409 when the proposal is no longer pending,
    then the four-eyes rule (403 ``self-approval-refused`` unless ``may_decide_own``). A lowered
    classification does not stop a rejection. The reason is stored on the version row for the
    proposer; the event never carries it.
    """
    term, version = await locked_proposal(uow.session, version_id)
    if version.proposed_by == actor_id and not may_decide_own:
        raise self_rejection_refused()
    await _end_proposal(
        uow,
        term,
        version,
        "rejected",
        VERSION_REJECTED,
        decided_by=actor_id,
        decided_at=func.now(),
        decision_reason=reason,
    )
    return term, version


async def withdraw_proposal(
    uow: UnitOfWork, version_id: uuid.UUID, *, actor_id: str
) -> tuple[GlossaryTerm, GlossaryTermVersion]:
    """The proposer takes back a pending proposal; one ``proposal_withdrawn`` event.

    409 when the proposal is no longer pending; anyone but its proposer gets 403
    ``proposal-not-yours``. A withdrawal records no decider.
    """
    term, version = await locked_proposal(uow.session, version_id)
    if version.proposed_by != actor_id:
        raise proposal_not_yours()
    await _end_proposal(uow, term, version, "withdrawn", PROPOSAL_WITHDRAWN)
    return term, version


async def _locked_terms(
    session: AsyncSession, term_ids: set[uuid.UUID]
) -> dict[uuid.UUID, GlossaryTerm]:
    """Lock several term rows in id order (one order for every writer, so no deadlock)."""
    rows = (
        await session.execute(
            select(GlossaryTerm)
            .where(GlossaryTerm.id.in_(term_ids))
            .order_by(GlossaryTerm.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars()
    return {row.id: row for row in rows}


def successor_refused() -> ProblemError:
    return field_error(
        "/body/replaced_by_term_id", "The successor must be another approved term you can see."
    )


async def deprecate_term(
    uow: UnitOfWork,
    term_id: uuid.UUID,
    *,
    actor_id: str,
    replaced_by: uuid.UUID | None,
    is_visible: Callable[[GlossaryTerm], bool],
) -> tuple[GlossaryTerm, bool]:
    """Deprecate an approved term (terminal); ``bool`` is True when it was newly deprecated.

    Locks the term (and the named successor, both in id order). An already deprecated term is a
    no-op with no event. A term that is not approved is 409 ``term-not-approved``, one with a
    pending proposal 409 ``term-has-pending-proposal``. The successor must be another approved
    term ``is_visible`` accepts; an unknown, hidden, unapproved or same term is one 422 on
    ``/body/replaced_by_term_id``, so the answer never tells a hidden term from a missing one.

    A deprecated term keeps resolving at its stable address and stays readable, but it no longer
    reserves its name or synonyms: the name check counts approved terms only.
    """
    session = uow.session
    wanted = {term_id} if replaced_by is None else {term_id, replaced_by}
    locked = await _locked_terms(session, wanted)
    term = locked.get(term_id)
    if term is None:
        raise not_found()
    if term.state == "deprecated":
        return term, False
    if term.state != "approved":
        raise term_not_approved()
    if await has_pending_proposal(session, term.id):
        raise term_has_pending_proposal()
    if replaced_by is not None:
        successor = locked.get(replaced_by)
        if (
            replaced_by == term.id
            or successor is None
            or successor.state != "approved"
            or not is_visible(successor)
        ):
            raise successor_refused()
    before = term_snapshot(term)
    term.state = "deprecated"
    term.deprecated_at = func.now()
    term.deprecated_by = actor_id
    term.replaced_by_term_id = replaced_by
    await session.flush()
    await session.refresh(term)
    uow.audit(
        TERM_DEPRECATED,
        TERM_AGGREGATE,
        term.id,
        before=before,
        after=term_snapshot(term),
        scope_path=term.ancestor_ids,
    )
    return term, True


async def confirm_review(
    uow: UnitOfWork,
    term_id: uuid.UUID,
    *,
    actor_id: str,
    review_by: date | None,
    today: date,
) -> GlossaryTerm:
    """Confirm an approved term is still valid: a new review date, no new version.

    The caller has already been found to be the term's owner or to hold ``glossary:approve`` at
    its folder. Locks the term, re-checks it is approved (409 ``term-not-approved`` for a
    proposed, rejected, withdrawn or deprecated term), sets ``review_by`` to the chosen date or
    12 months from today (a past date is a 422), stamps ``last_confirmed_at`` and
    ``last_confirmed_by``, and records one ``review_confirmed`` event.
    """
    session = uow.session
    term = await locked_term(session, term_id)
    if term.state != "approved":
        raise term_not_approved()
    next_review = review_date(review_by, today)
    before = term_snapshot(term)
    term.review_by = next_review
    term.last_confirmed_at = func.now()
    term.last_confirmed_by = actor_id
    await session.flush()
    await session.refresh(term)
    uow.audit(
        REVIEW_CONFIRMED,
        TERM_AGGREGATE,
        term.id,
        before=before,
        after=term_snapshot(term),
        scope_path=term.ancestor_ids,
    )
    return term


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
