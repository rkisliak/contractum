"""Candidate rows on their refusal and race paths, driven against the real database.

A merge chain is followed to its owner (and never loops), an empty cluster files nothing, a
candidate with no evidence is not shown, and a steward decision names its refusal: unknown 404,
closed 409, foreign target 422, forbidden 403, identity down 503. Nothing a refused call touches
is written.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import pytest
from dc_auth.authorizer import AuthorizerUnavailable, Decision, FolderFacts, FolderScope, Outcome
from dc_auth.principal import Principal
from dc_contracts.glossary import candidate_actions, candidates
from dc_contracts.glossary.models import GlossaryCandidate
from dc_contracts.models import OutboxEvent
from dc_core.actor import system_actor
from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]

SCOPE: tuple[uuid.UUID, ...] = ()
EVERYTHING = candidates.CandidateScopes(
    published=FolderScope(all=True), curate=FolderScope(all=True)
)


@asynccontextmanager
async def unit(stack: Any) -> AsyncIterator[UnitOfWork]:
    async with UnitOfWork(
        stack.contracts_app.state.session_factory,
        actor=system_actor("test"),
        outbox_model=OutboxEvent,
        service="contracts",
    ) as uow:
        yield uow


async def add(uow: UnitOfWork, partition: uuid.UUID, state: str = "open") -> GlossaryCandidate:
    row = GlossaryCandidate(partition_folder_id=partition, state=state)
    uow.session.add(row)
    await uow.session.flush()
    return row


def refused(caught: pytest.ExceptionInfo[ProblemError], status: int, slug: str) -> None:
    assert (caught.value.status, caught.value.slug) == (status, slug)


async def test_a_merge_chain_is_followed_to_its_owner_and_never_loops(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack, unit(stack) as uow:
        partition = uuid.uuid4()
        first, second = await add(uow, partition), await add(uow, partition)
        first.merged_into_id = second.id
        await uow.session.flush()
        assert await candidates._resolve_owner(uow.session, first.id) == second.id
        assert await candidates._resolve_owner(uow.session, second.id) == second.id
        # A cycle cannot be made through the routes; the walk still ends.
        second.merged_into_id = first.id
        await uow.session.flush()
        assert await candidates._resolve_owner(uow.session, first.id) in {first.id, second.id}


async def test_an_empty_cluster_files_nothing(make_stack: MakeStack) -> None:
    async with make_stack() as stack, unit(stack) as uow:
        assert await candidates.assign_clusters(uow.session, uuid.uuid4(), [[]]) == 0


async def test_a_candidate_without_evidence_is_not_shown(make_stack: MakeStack) -> None:
    async with make_stack() as stack, unit(stack) as uow:
        bare = await add(uow, uuid.uuid4())
        assert await candidates.get_candidate(uow.session, EVERYTHING, uuid.uuid4()) is None
        assert await candidates.get_candidate(uow.session, EVERYTHING, bare.id) is None


async def test_a_decision_names_its_refusal_and_writes_nothing(make_stack: MakeStack) -> None:
    async with make_stack() as stack, unit(stack) as uow:
        partition = uuid.uuid4()
        open_one, other_open = await add(uow, partition), await add(uow, partition)
        foreign = await add(uow, uuid.uuid4())
        dismissed = await add(uow, partition, "dismissed")
        unknown = uuid.uuid4()

        with pytest.raises(ProblemError) as caught:
            await candidate_actions.update_meaning(uow, unknown, {}, scope_path=SCOPE)
        refused(caught, 404, "not-found")
        with pytest.raises(ProblemError) as caught:
            await candidate_actions.dismiss_candidate(uow, unknown, "no", scope_path=SCOPE)
        refused(caught, 404, "not-found")
        with pytest.raises(ProblemError) as caught:
            await candidate_actions.dismiss_candidate(uow, dismissed.id, "again", scope_path=SCOPE)
        refused(caught, 409, "candidate-closed")

        merges = [
            (open_one.id, open_one.id, 422, "candidate-merge-refused"),
            (unknown, other_open.id, 404, "not-found"),
            (dismissed.id, other_open.id, 409, "candidate-closed"),
            (open_one.id, unknown, 422, "candidate-merge-refused"),
            (open_one.id, dismissed.id, 422, "candidate-merge-refused"),
            (open_one.id, foreign.id, 422, "candidate-merge-refused"),
        ]
        for source, target, status, slug in merges:
            with pytest.raises(ProblemError) as caught:
                await candidate_actions.merge_candidates(uow, source, target, scope_path=SCOPE)
            refused(caught, status, slug)
        assert open_one.state == "open"
        assert open_one.merged_into_id is None


class _Authorizer:
    def __init__(self, decision: Decision | None) -> None:
        self._decision = decision

    async def check(self, *args: Any, **kwargs: Any) -> Decision:
        if self._decision is None:
            raise AuthorizerUnavailable("down")
        return self._decision


def _facts(partition: uuid.UUID, folder: uuid.UUID) -> FolderFacts:
    return FolderFacts(
        id=folder,
        kind="team",
        slug="team",
        path="org.team",
        ancestor_ids=(partition, folder),
        organization_id=partition,
        archived=False,
    )


async def test_the_promotion_folder_check_names_identity_doubt_and_a_missing_right() -> None:
    partition, folder = uuid.uuid4(), uuid.uuid4()
    principal = Principal(
        id="fake:steward",
        type="user",
        display="steward",
        issuer="fake",
        subject="steward",
        via="jwt",
    )
    down = _Authorizer(None)
    with pytest.raises(ProblemError) as caught:
        await candidate_actions.check_promote_target(down, principal, partition, folder)
    refused(caught, 503, "service-unavailable")

    forbidden = _Authorizer(Decision(outcome=Outcome.FORBIDDEN, folder=_facts(partition, folder)))
    with pytest.raises(ProblemError) as caught:
        await candidate_actions.check_promote_target(forbidden, principal, partition, folder)
    refused(caught, 403, "forbidden")


async def test_a_candidate_cannot_be_promoted_outside_its_partition(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack, unit(stack) as uow:
        partition, elsewhere, folder = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        row = await add(uow, partition)
        content: Any = None  # refused before the term is built
        with pytest.raises(ProblemError) as caught:
            await candidate_actions.promote_candidate(
                uow, row.id, _facts(elsewhere, folder), content, scope_path=SCOPE
            )
        refused(caught, 422, "candidate-target-refused")
        assert row.state == "open"
        assert row.term_id is None
