"""What a folder still holds in contracts, and the permanent removal of its leftovers.

Quick 261119-0v1 (deleting a folder, identity orchestrates). ``folder_usage`` answers two kinds
of counts for one folder:

* **Blockers** (live things): contracts that are not soft-deleted, in any lifecycle state drafts
  included; every template (templates have no soft delete); subscriber cards that are not archived;
  glossary terms that are proposed, approved or deprecated.
* **Purges** (leftovers): contracts already soft-deleted, archived subscriber cards, glossary
  terms that were only ever rejected or withdrawn (a term in those states was never approved: an
  approved term only moves on to deprecated), and the abbreviation list of an Organization folder
  (``glossary_abbreviation`` rows keyed by the folder id). The list never blocks; it is kept only
  while a term of the Organization is left in a folder below, which a delete through identity
  never meets (subfolders block it).

``purge_folder`` permanently removes the leftovers, and only when no blocker is left (409
``folder-not-empty`` otherwise, so a direct call can never purge next to live contracts). It is
idempotent: a second call finds nothing and removes nothing.

What is deleted, in dependency order, all inside one transaction with the delete-guard bypass
``dc.folder_purge`` switched on for that transaction only (migration 0017; the triggers still
refuse the delete unless the parent contract is soft-deleted or the card is archived and the pin
has ended, so a live contract's immutable rows are never reachable):

1. the Latest pointer of each purged contract is cleared (it is a composite foreign key into the
   versions about to go);
2. ``contract_reference``, ``contract_term_binding`` and ``contract_ruleset_attachment`` rows of
   the purged contracts;
3. ended ``card_subscription`` rows (history) of the purged contracts and of the purged cards,
   from any card or contract: a pin of another card on a deleted contract has ended already, since
   a delete is refused while a pin is active;
4. the notices, deliveries, webhook secret and members of the purged cards;
5. every ``contract_version`` of the purged contracts (drafts, published, unpublished);
6. ``origin_contract_id``/``origin_version_id`` of any contract that was copied from a purged
   contract are cleared (provenance only; the copy lives on, the provenance link is lost);
7. the contracts and the cards themselves;
8. for each never-approved glossary term: the notice dismissals of its versions, its search keys,
   its versions, then the term (migration 0020's delete triggers honour the same setting, and only
   for a term with no approved or superseded version, so an approved term is never reachable; the
   term's version pointers clear themselves, ``ON DELETE SET NULL``);
9. the folder's abbreviation list, when the folder is an Organization (no trigger guards it);
10. the glossary candidate data of the folder (derived, never a blocker or a leftover kind): the
    evidence rows whose folder is the folder or below it, the candidate uploads of those folders,
    and, when the folder is a candidate partition (an Organization), the partition's keys,
    candidates and partition row. The other partitions touched are marked dirty, so the next
    detector pass groups them again. A candidate's link to a purged term is cleared before step 8.

Lock order: the folder's contract rows, its card rows, the Organization list's advisory lock,
then the folder's term rows, each ``FOR UPDATE`` in id order. A list change takes the list lock
before its share locks on the Organization's terms (``abbreviations.lock_organization_list``), so
the two never wait for each other in a cycle; a new term waits for the list lock in shared mode.
The list lock is taken for every folder, as a folder that is not an Organization has no list
and nobody else takes its lock.

``validation_run`` rows in the validation service and audit events are history and stay; notices
other cards received about a purged contract stay too (no foreign key).
The write is one counts-only audit event (``folder.purged``), no document content.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, cast

from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork
from sqlalchemy import CursorResult, delete, exists, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.abbreviations import hold_organization_list
from dc_contracts.glossary.candidates import mark_dirty
from dc_contracts.glossary.keys import organization_terms
from dc_contracts.glossary.models import (
    GlossaryAbbreviation,
    GlossaryCandidate,
    GlossaryCandidateEvidence,
    GlossaryCandidateKey,
    GlossaryCandidateUpload,
    GlossaryDetectPartition,
    GlossaryNoticeDismissal,
    GlossaryTerm,
    GlossaryTermKey,
    GlossaryTermVersion,
)
from dc_contracts.models import (
    CardMember,
    CardNotice,
    CardNoticeDelivery,
    CardSubscription,
    CardWebhookSecret,
    Contract,
    ContractReference,
    ContractRuleSetAttachment,
    ContractTermBinding,
    ContractVersion,
    SubscriberCard,
    Template,
)

PURGE_SETTING = "dc.folder_purge"
# Term states that block a folder delete; the other two (rejected, withdrawn) are leftovers.
LIVE_TERM_STATES = ("proposed", "approved", "deprecated")
WITHDRAWN_TERM_STATES = ("rejected", "withdrawn")
# The contracts-side blocker kinds, in the order identity lists them.
BLOCKER_KINDS = ("contracts", "templates", "subscriber_cards", "glossary_terms")


async def _affected(session: AsyncSession, stmt: Any) -> int:
    """Rows a DML statement touched."""
    result = cast("CursorResult[Any]", await session.execute(stmt))
    return int(result.rowcount)


async def _count(session: AsyncSession, stmt: Any) -> int:
    return int((await session.execute(stmt)).scalar_one())


async def _abbreviations_to_purge(session: AsyncSession, folder_id: uuid.UUID) -> int:
    """The rows of the folder's abbreviation list that go with it (0 unless an Organization).

    All of them, unless a term of the Organization is left in a folder below: its search keys
    still come from the list, so the list stays with it.
    """
    below = select(
        exists().where(organization_terms(folder_id), GlossaryTerm.folder_id != folder_id)
    )
    if (await session.execute(below)).scalar_one():
        return 0
    return await _count(
        session,
        select(func.count())
        .select_from(GlossaryAbbreviation)
        .where(GlossaryAbbreviation.organization_id == folder_id),
    )


async def folder_usage(session: AsyncSession, folder_id: uuid.UUID) -> dict[str, int]:
    """Blocker and purge counts for ``folder_id`` (counts only; no visibility trimming)."""
    contracts = select(func.count()).select_from(Contract).where(Contract.folder_id == folder_id)
    cards = (
        select(func.count())
        .select_from(SubscriberCard)
        .where(SubscriberCard.folder_id == folder_id)
    )
    terms = (
        select(func.count()).select_from(GlossaryTerm).where(GlossaryTerm.folder_id == folder_id)
    )
    return {
        "contracts": await _count(session, contracts.where(Contract.deleted_at.is_(None))),
        "deleted_contracts": await _count(
            session, contracts.where(Contract.deleted_at.is_not(None))
        ),
        "templates": await _count(
            session,
            select(func.count()).select_from(Template).where(Template.folder_id == folder_id),
        ),
        "subscriber_cards": await _count(
            session, cards.where(SubscriberCard.archived_at.is_(None))
        ),
        "archived_subscriber_cards": await _count(
            session, cards.where(SubscriberCard.archived_at.is_not(None))
        ),
        "glossary_terms": await _count(
            session, terms.where(GlossaryTerm.state.in_(LIVE_TERM_STATES))
        ),
        "glossary_terms_withdrawn": await _count(
            session, terms.where(GlossaryTerm.state.in_(WITHDRAWN_TERM_STATES))
        ),
        "glossary_abbreviations": await _abbreviations_to_purge(session, folder_id),
    }


def _not_empty(usage: dict[str, int]) -> ProblemError:
    blockers = [{"kind": kind, "count": usage[kind]} for kind in BLOCKER_KINDS if usage[kind] > 0]
    return ProblemError(
        409,
        "folder-not-empty",
        "Conflict",
        "The folder is not empty. Move or delete what it contains first.",
        blockers=blockers,
    )


async def purge_folder(
    uow: UnitOfWork, folder_id: uuid.UUID, scope_path: tuple[uuid.UUID, ...]
) -> dict[str, int]:
    """Permanently remove the soft-deleted contracts, archived cards, never-approved terms and
    an Organization's abbreviation list.

    Returns the removed counts and records one ``folder.purged`` event (counts only), even when
    nothing was there to remove (the call itself is the audited act). Locks the folder's contract
    and card rows, the Organization list and the folder's term rows first (the order in the module
    notes), so a restore, an archive undo, a new proposal on a rejected term or a list change
    cannot interleave.
    """
    session = uow.session
    contract_ids = (
        (
            await session.execute(
                select(Contract.id)
                .where(Contract.folder_id == folder_id)
                .order_by(Contract.id)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    card_ids = (
        (
            await session.execute(
                select(SubscriberCard.id)
                .where(SubscriberCard.folder_id == folder_id)
                .order_by(SubscriberCard.id)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    # Before the term rows, as a list change does (see the lock order in the module notes).
    await hold_organization_list(session, folder_id)
    term_ids = (
        (
            await session.execute(
                select(GlossaryTerm.id)
                .where(GlossaryTerm.folder_id == folder_id)
                .order_by(GlossaryTerm.id)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    usage = await folder_usage(session, folder_id)
    if any(usage[kind] for kind in BLOCKER_KINDS):
        raise _not_empty(usage)

    # Only deleted contracts, archived cards and never-approved terms are left in the folder now.
    versions = 0
    subscriptions = 0
    origin_cleared = 0
    if contract_ids or card_ids or term_ids:
        # Transaction-local: the guard triggers read it, and it dies with this transaction.
        await session.execute(text("SELECT set_config(:name, 'on', true)"), {"name": PURGE_SETTING})
    if contract_ids or card_ids:
        active_pin = await _count(
            session,
            select(func.count())
            .select_from(CardSubscription)
            .where(
                CardSubscription.ended_at.is_(None),
                (CardSubscription.contract_id.in_(contract_ids))
                | (CardSubscription.card_id.in_(card_ids)),
            ),
        )
        if active_pin:  # unreachable by the delete and archive guards; refuse rather than guess
            raise ProblemError(
                409, "conflict", "Conflict", "A deleted contract or archived card is still pinned."
            )
        await session.execute(
            update(Contract)
            .where(Contract.id.in_(contract_ids))
            .values(latest_version_id=None, origin_contract_id=None, origin_version_id=None)
        )
        await session.execute(
            delete(ContractReference).where(ContractReference.source_contract_id.in_(contract_ids))
        )
        await session.execute(
            delete(ContractTermBinding).where(ContractTermBinding.contract_id.in_(contract_ids))
        )
        await session.execute(
            delete(ContractRuleSetAttachment).where(
                ContractRuleSetAttachment.contract_id.in_(contract_ids)
            )
        )
        subscriptions = await _affected(
            session,
            delete(CardSubscription).where(
                CardSubscription.contract_id.in_(contract_ids)
                | CardSubscription.card_id.in_(card_ids)
            ),
        )
        notice_ids = select(CardNotice.id).where(CardNotice.card_id.in_(card_ids))
        await session.execute(
            delete(CardNoticeDelivery).where(CardNoticeDelivery.notice_id.in_(notice_ids))
        )
        await session.execute(delete(CardNotice).where(CardNotice.card_id.in_(card_ids)))
        await session.execute(
            delete(CardWebhookSecret).where(CardWebhookSecret.card_id.in_(card_ids))
        )
        await session.execute(delete(CardMember).where(CardMember.card_id.in_(card_ids)))
        versions = await _affected(
            session,
            delete(ContractVersion).where(ContractVersion.contract_id.in_(contract_ids)),
        )
        # Copies elsewhere keep their own rows; only the provenance link to a purged source goes.
        origin_cleared = await _affected(
            session,
            update(Contract)
            .where(Contract.origin_contract_id.in_(contract_ids))
            .values(origin_contract_id=None, origin_version_id=None),
        )
        await session.execute(delete(Contract).where(Contract.id.in_(contract_ids)))
        await session.execute(delete(SubscriberCard).where(SubscriberCard.id.in_(card_ids)))
    if term_ids:
        await session.execute(
            update(GlossaryCandidate)
            .where(GlossaryCandidate.term_id.in_(term_ids))
            .values(term_id=None)
        )
        await _purge_terms(session, term_ids)
    abbreviations = 0
    if usage["glossary_abbreviations"]:
        abbreviations = await _affected(
            session,
            delete(GlossaryAbbreviation).where(GlossaryAbbreviation.organization_id == folder_id),
        )

    await _purge_candidates(session, folder_id)

    counts = {
        "deleted_contracts": len(contract_ids),
        "contract_versions": versions,
        "archived_subscriber_cards": len(card_ids),
        "card_subscriptions": subscriptions,
        "origin_cleared": origin_cleared,
        "glossary_terms_withdrawn": len(term_ids),
        "glossary_abbreviations": abbreviations,
    }
    uow.audit(
        "folder.purged",
        "folder",
        folder_id,
        before=None,
        after=counts,
        scope_path=scope_path,
    )
    await uow.commit()
    return counts


async def _purge_candidates(session: AsyncSession, folder_id: uuid.UUID) -> None:
    """Step 10: the folder's candidate evidence and uploads, and its partition if it is one."""
    inside = or_(
        GlossaryCandidateEvidence.folder_id == folder_id,
        GlossaryCandidateEvidence.folder_ancestor_ids.contains([folder_id]),
    )
    touched = set(
        (
            await session.execute(
                delete(GlossaryCandidateEvidence)
                .where(inside)
                .returning(GlossaryCandidateEvidence.partition_folder_id)
            )
        )
        .scalars()
        .all()
    )
    uploads = select(GlossaryCandidateUpload.id).where(
        or_(
            GlossaryCandidateUpload.folder_id == folder_id,
            GlossaryCandidateUpload.partition_folder_id == folder_id,
        )
    )
    await session.execute(
        delete(GlossaryCandidateEvidence).where(GlossaryCandidateEvidence.upload_id.in_(uploads))
    )
    await session.execute(
        delete(GlossaryCandidateUpload).where(GlossaryCandidateUpload.id.in_(uploads))
    )
    await session.execute(
        delete(GlossaryCandidateEvidence).where(
            GlossaryCandidateEvidence.partition_folder_id == folder_id
        )
    )
    await session.execute(
        delete(GlossaryCandidateKey).where(GlossaryCandidateKey.partition_folder_id == folder_id)
    )
    await session.execute(
        update(GlossaryCandidate)
        .where(GlossaryCandidate.partition_folder_id == folder_id)
        .values(merged_into_id=None)
    )
    await session.execute(
        delete(GlossaryCandidate).where(GlossaryCandidate.partition_folder_id == folder_id)
    )
    await session.execute(
        delete(GlossaryDetectPartition).where(
            GlossaryDetectPartition.partition_folder_id == folder_id
        )
    )
    touched.discard(folder_id)
    await mark_dirty(session, sorted(touched, key=str))


async def _purge_terms(session: AsyncSession, term_ids: Sequence[uuid.UUID]) -> None:
    """Delete never-approved terms with their dismissals, keys and versions, in that order.

    Runs under the purge setting; the 0020 triggers refuse any term or version that was ever
    approved, so a wrong id aborts the whole purge transaction instead of removing a live term.
    """
    version_ids = select(GlossaryTermVersion.id).where(GlossaryTermVersion.term_id.in_(term_ids))
    await session.execute(
        delete(GlossaryNoticeDismissal).where(GlossaryNoticeDismissal.version_id.in_(version_ids))
    )
    await session.execute(delete(GlossaryTermKey).where(GlossaryTermKey.term_id.in_(term_ids)))
    await session.execute(
        delete(GlossaryTermVersion).where(GlossaryTermVersion.term_id.in_(term_ids))
    )
    await session.execute(delete(GlossaryTerm).where(GlossaryTerm.id.in_(term_ids)))
