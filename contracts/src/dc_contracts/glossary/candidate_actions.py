"""Steward decisions on glossary candidates: fix the meaning, merge, dismiss and promote (DETC-03).

Each action is one audited write in the caller's unit of work (aggregate ``glossary_candidate``),
with the candidate snapshot from ``__audit_fields__`` (ids, state, decider, never the fixed
meaning or a dismissal reason). The route authorised ``glossary:curate`` at the candidate's
partition folder and checked that the caller sees the candidate before any of these run.

* Every action locks the candidate row first and refuses one that is not open (409
  ``candidate-closed``): a dismissed candidate stays dismissed, a merged one forwards to its
  target, a promoted one stays promoted. The detector keeps filing new evidence under them.
* ``merge_candidates`` locks both candidates in id order, then the source's key rows, and moves
  the keys to the target (the key ownership unique constraint keeps one owner per key).
* ``promote_candidate`` creates a Proposed term through ``service.insert_proposed_term``, the
  insert of the propose route, after the route ran the propose checks (owner, related terms,
  visible name conflicts) and :func:`check_promote_target`. It never approves, binds or activates
  anything: the term waits in the review queue like any proposal.

Identity is asked before any lock (the target check, the owner and the scopes), never under one.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from dc_auth.authorizer import AuthorizerUnavailable, Decision, FolderFacts, Outcome
from dc_auth.principal import Principal
from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.events import (
    CANDIDATE_AGGREGATE,
    CANDIDATE_DISMISSED,
    CANDIDATE_MERGED,
    CANDIDATE_PROMOTED,
    CANDIDATE_UPDATED,
)
from dc_contracts.glossary.models import (
    GlossaryCandidate,
    GlossaryCandidateKey,
    GlossaryTerm,
    GlossaryTermVersion,
)
from dc_contracts.glossary.service import TermContent, insert_proposed_term, not_found
from dc_contracts.glossary.visibility import unavailable

CURATE = "glossary:curate"
DISMISS_REASON_MAX_CHARS = 500
MEANING_FIELDS = ("name", "definition", "logical_type")


def candidate_closed() -> ProblemError:
    """409 ``candidate-closed``: the candidate was dismissed, merged or promoted already."""
    return ProblemError(
        409,
        "candidate-closed",
        "Conflict",
        "The candidate is no longer open: it was dismissed, merged or promoted.",
    )


def merge_refused() -> ProblemError:
    """422 ``candidate-merge-refused``: the same for itself, unknown, hidden, closed and foreign."""
    return ProblemError(
        422,
        "candidate-merge-refused",
        "Unprocessable Content",
        "A candidate merges only into another open candidate of the same Organization that you "
        "can see.",
    )


def target_refused() -> ProblemError:
    """422 ``candidate-target-refused``: the folder is outside the candidate's partition."""
    return ProblemError(
        422,
        "candidate-target-refused",
        "Unprocessable Content",
        "Promote the candidate into its own Organization folder or a folder below it that you "
        "can see.",
    )


def _archived() -> ProblemError:
    return ProblemError(
        409, "folder-archived", "Conflict", "The folder is archived; its subtree is read-only."
    )


async def _locked(
    session: AsyncSession, candidate_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, GlossaryCandidate]:
    """Lock the candidate rows ``FOR UPDATE`` in id order; returns the rows found."""
    rows = (
        await session.scalars(
            select(GlossaryCandidate)
            .where(GlossaryCandidate.id.in_(sorted(set(candidate_ids))))
            .order_by(GlossaryCandidate.id)
            .with_for_update()
        )
    ).all()
    return {row.id: row for row in rows}


async def _locked_open(uow: UnitOfWork, candidate_id: uuid.UUID) -> GlossaryCandidate:
    candidate = (await _locked(uow.session, [candidate_id])).get(candidate_id)
    if candidate is None:
        raise not_found()
    if candidate.state != "open":
        raise candidate_closed()
    return candidate


def _audit(
    uow: UnitOfWork,
    action: str,
    candidate: GlossaryCandidate,
    before: dict[str, Any],
    scope_path: Sequence[uuid.UUID],
    **extra: Any,
) -> None:
    uow.audit(
        action,
        CANDIDATE_AGGREGATE,
        candidate.id,
        before=before,
        after={**UnitOfWork.snapshot(candidate), **extra},
        scope_path=scope_path,
    )


async def _decided(uow: UnitOfWork, candidate: GlossaryCandidate, state: str) -> None:
    candidate.state = state
    candidate.decided_by = uow.actor.id
    candidate.decided_at = await uow.session.scalar(select(func.now()))


async def update_meaning(
    uow: UnitOfWork,
    candidate_id: uuid.UUID,
    changes: dict[str, str | None],
    *,
    scope_path: Sequence[uuid.UUID],
) -> GlossaryCandidate:
    """Store the steward's fixed meaning (``name``, ``definition``, ``logical_type``; null clears).

    The event names the changed fields only, never their text.
    """
    candidate = await _locked_open(uow, candidate_id)
    before = UnitOfWork.snapshot(candidate)
    columns = {
        "name": "meaning_name",
        "definition": "meaning_definition",
        "logical_type": "meaning_logical_type",
    }
    for field in MEANING_FIELDS:
        if field in changes:
            setattr(candidate, columns[field], changes[field])
    await uow.session.flush()
    _audit(
        uow,
        CANDIDATE_UPDATED,
        candidate,
        before,
        scope_path,
        fields=[field for field in MEANING_FIELDS if field in changes],
    )
    return candidate


async def merge_candidates(
    uow: UnitOfWork,
    source_id: uuid.UUID,
    target_id: uuid.UUID,
    *,
    scope_path: Sequence[uuid.UUID],
) -> GlossaryCandidate:
    """Move the source's keys to the target; the source becomes ``merged`` into it.

    The route checked that the caller sees both. The same candidate, another partition and a
    target that is not open are one 422 ``candidate-merge-refused``; a source that is not open is
    409 ``candidate-closed``.
    """
    if source_id == target_id:
        raise merge_refused()
    locked = await _locked(uow.session, [source_id, target_id])
    source, target = locked.get(source_id), locked.get(target_id)
    if source is None:
        raise not_found()
    if source.state != "open":
        raise candidate_closed()
    if (
        target is None
        or target.state != "open"
        or target.partition_folder_id != source.partition_folder_id
    ):
        raise merge_refused()
    before = UnitOfWork.snapshot(source)
    # Lock the moving key rows in id order before the update (a detector pass inserts keys).
    await uow.session.execute(
        select(GlossaryCandidateKey.id)
        .where(GlossaryCandidateKey.candidate_id == source.id)
        .order_by(GlossaryCandidateKey.id)
        .with_for_update()
    )
    moved = await uow.session.execute(
        update(GlossaryCandidateKey)
        .where(GlossaryCandidateKey.candidate_id == source.id)
        .values(candidate_id=target.id)
        .returning(GlossaryCandidateKey.id)
    )
    keys = len(moved.all())
    source.merged_into_id = target.id
    await _decided(uow, source, "merged")
    await uow.session.flush()
    _audit(uow, CANDIDATE_MERGED, source, before, scope_path, keys_moved=keys)
    return target


async def dismiss_candidate(
    uow: UnitOfWork,
    candidate_id: uuid.UUID,
    reason: str,
    *,
    scope_path: Sequence[uuid.UUID],
) -> GlossaryCandidate:
    """Dismiss for good: the reason stays in the row (never in the event)."""
    candidate = await _locked_open(uow, candidate_id)
    before = UnitOfWork.snapshot(candidate)
    candidate.dismiss_reason = reason
    await _decided(uow, candidate, "dismissed")
    await uow.session.flush()
    _audit(uow, CANDIDATE_DISMISSED, candidate, before, scope_path)
    return candidate


async def check_promote_target(
    authorizer: Any,
    principal: Principal,
    partition_folder_id: uuid.UUID,
    folder_id: uuid.UUID,
) -> FolderFacts:
    """The promotion folder: the partition folder or one below it, curated by the caller.

    An unknown or unreadable folder and one outside the partition are the same 422
    ``candidate-target-refused``; a visible folder inside it without ``glossary:curate`` is 403;
    an archived one is 409 ``folder-archived``. Call it before any lock (it asks identity).
    """
    try:
        decision: Decision = await authorizer.check(principal, CURATE, folder_id, fresh=True)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    facts = decision.folder
    if (
        decision.outcome is Outcome.NOT_FOUND
        or facts is None
        or partition_folder_id not in facts.ancestor_ids
    ):
        raise target_refused()
    if decision.outcome is not Outcome.ALLOW:
        raise ProblemError(
            403, "forbidden", "Forbidden", "You are not permitted to perform this action."
        )
    if facts.archived:
        raise _archived()
    return facts


@dataclass(frozen=True)
class Promotion:
    candidate: GlossaryCandidate
    term: GlossaryTerm
    version: GlossaryTermVersion


async def promote_candidate(
    uow: UnitOfWork,
    candidate_id: uuid.UUID,
    facts: FolderFacts,
    content: TermContent,
    *,
    scope_path: Sequence[uuid.UUID],
) -> Promotion:
    """Turn an open candidate into a Proposed term in ``facts`` (one event, nothing approved).

    The route ran :func:`check_promote_target` and the propose checks first. The term lands
    ``proposed`` with version 1.0, exactly like a proposal through the propose route, and the
    candidate records the term id; the event names the candidate, term and version ids.
    """
    candidate = await _locked_open(uow, candidate_id)
    if candidate.partition_folder_id not in facts.ancestor_ids:
        raise target_refused()
    before = UnitOfWork.snapshot(candidate)
    term, version = await insert_proposed_term(uow.session, facts, content, actor_id=uow.actor.id)
    candidate.term_id = term.id
    await _decided(uow, candidate, "promoted")
    await uow.session.flush()
    _audit(
        uow,
        CANDIDATE_PROMOTED,
        candidate,
        before,
        scope_path,
        version_id=str(version.id),
        folder_id=str(facts.id),
    )
    return Promotion(candidate=candidate, term=term, version=version)


__all__ = [
    "DISMISS_REASON_MAX_CHARS",
    "MEANING_FIELDS",
    "Promotion",
    "candidate_closed",
    "check_promote_target",
    "dismiss_candidate",
    "merge_candidates",
    "merge_refused",
    "promote_candidate",
    "target_refused",
    "update_meaning",
]
