"""Every glossary audit action is a valid NATS subject; only a breaking approval notifies.

The action names are the public audit vocabulary of the glossary: the audit query filters on them
and the term History tab reads them. Each one must split into valid subject tokens and start with
its own aggregate type. ``notices.handle_payload`` ignores every one of them except
``glossary_term.version_approved``, whose handler notifies only for a breaking approval (IMPC-03,
tested in ``test_term_breaking_notice.py``).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from dc_contracts.glossary import events
from dc_contracts.notices import EVENT_HANDLERS, handle_payload
from dc_core.events import subject_for
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

pytestmark = pytest.mark.unit

ACTION_NAMES = sorted(
    value
    for name, value in vars(events).items()
    if name.isupper() and isinstance(value, str) and not name.endswith("_AGGREGATE")
)
EXPECTED = {
    "glossary_term.proposed",
    "glossary_term.version_proposed",
    "glossary_term.version_approved",
    "glossary_term.version_rejected",
    "glossary_term.proposal_withdrawn",
    "glossary_term.deprecated",
    "glossary_term.review_confirmed",
    "glossary_import.completed",
    "glossary_abbreviation.added",
    "glossary_abbreviation.removed",
    "glossary_candidate.updated",
    "glossary_candidate.merged",
    "glossary_candidate.dismissed",
    "glossary_candidate.promoted",
    "glossary_candidate_source.uploaded",
}


@pytest.fixture
async def no_query_sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions on an engine that never connects: an ignored event must not reach the database."""
    engine = create_async_engine("postgresql+psycopg://nobody@127.0.0.1:1/never")
    try:
        yield async_sessionmaker(engine)
    finally:
        await engine.dispose()


def test_the_action_constants_are_exactly_the_documented_set() -> None:
    assert set(ACTION_NAMES) == EXPECTED
    assert set(events.ACTION_AGGREGATES) == EXPECTED


@pytest.mark.parametrize("action", sorted(EXPECTED))
def test_each_action_maps_to_a_valid_subject_under_its_own_aggregate(action: str) -> None:
    aggregate = events.ACTION_AGGREGATES[action]
    assert action.split(".")[0] == aggregate
    subject = subject_for("contracts", aggregate, action)
    assert subject == f"audit.contracts.{aggregate}.{action}"


@pytest.mark.parametrize("action", sorted(set(EXPECTED) - {events.VERSION_APPROVED}))
async def test_the_notices_consumer_ignores_every_other_glossary_action(
    action: str, no_query_sessions: async_sessionmaker[AsyncSession]
) -> None:
    # Only a breaking approval notifies (``notices._term_breaking_approved``, IMPC-03); its
    # branches are in ``test_term_breaking_notice.py``.
    assert action not in EVENT_HANDLERS
    aggregate = events.ACTION_AGGREGATES[action]
    envelope = {
        "event_id": str(uuid.uuid4()),
        "occurred_at": datetime.now(UTC).isoformat(),
        "service": "contracts",
        "aggregate_type": aggregate,
        "aggregate_id": str(uuid.uuid4()),
        "action": action,
        "actor": {"type": "user", "id": "u1"},
        "before": None,
        "after": {"id": str(uuid.uuid4()), "state": "approved"},
    }
    handled = await handle_payload(
        no_query_sessions,
        json.dumps(envelope).encode(),
        subject=subject_for("contracts", aggregate, action),
    )
    assert handled == 0
