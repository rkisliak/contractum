"""Attachment reads and writes for a contract that does not exist answer ``not-found``.

The routes resolve the contract's folder first, so a missing contract is normally refused before
these functions run; the functions still refuse it themselves, and write nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import pytest
from dc_contracts.attachments import attach, list_attachments
from dc_contracts.models import OutboxEvent
from dc_core.actor import system_actor
from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]


@asynccontextmanager
async def unit(stack: Any) -> AsyncIterator[UnitOfWork]:
    async with UnitOfWork(
        stack.contracts_app.state.session_factory,
        actor=system_actor("test"),
        outbox_model=OutboxEvent,
        service="contracts",
    ) as uow:
        yield uow


async def test_listing_the_attachments_of_an_unknown_contract_is_not_found(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack, unit(stack) as uow:
        with pytest.raises(ProblemError) as caught:
            await list_attachments(uow.session, uuid.uuid4())
        assert (caught.value.status, caught.value.slug) == (404, "not-found")


async def test_attaching_to_an_unknown_contract_is_not_found_before_validation_is_asked(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack, unit(stack) as uow:
        unused: Any = None  # validation is never reached
        with pytest.raises(ProblemError) as caught:
            await attach(uow, unused, "token", uuid.uuid4(), uuid.uuid4(), "latest")
        assert (caught.value.status, caught.value.slug) == (404, "not-found")
