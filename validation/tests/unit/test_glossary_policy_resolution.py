"""Resolving the glossary-binding switch over a folder chain (MAND-02, MAND-03).

The strongest level in the chain wins, a lower folder can only add a level, and per level the
earliest ``enforce_at`` decides when it blocks and supplies the grace for new matches.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from dc_validation.glossary_policy import (
    INACTIVE,
    NO_POLICY,
    PolicyRow,
    effective_mode,
    resolve_glossary_policy,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
ORG = uuid.UUID("00000000-0000-7000-8000-000000000001")
TEAM = uuid.UUID("00000000-0000-7000-8000-000000000003")


def row(
    folder: uuid.UUID,
    mode: str,
    matching_at: datetime,
    every_at: datetime | None = None,
    grace: int = 14,
) -> PolicyRow:
    return PolicyRow(
        folder_id=folder,
        mode="every" if mode == "every" else "matching",
        matching_enforce_at=matching_at,
        every_enforce_at=every_at,
        grace_days=grace,
    )


def test_no_rows_means_both_levels_are_inactive() -> None:
    policy = resolve_glossary_policy([], NOW)
    assert policy == NO_POLICY
    assert policy.matching == INACTIVE
    assert policy.every == INACTIVE
    assert not policy.active
    assert effective_mode(policy) is None


def test_matching_at_the_org_and_every_at_the_team_are_both_active() -> None:
    t1, t2 = NOW - timedelta(days=3), NOW + timedelta(days=5)
    policy = resolve_glossary_policy(
        [row(ORG, "matching", t1, grace=7), row(TEAM, "every", t2, t2, grace=10)], NOW
    )
    assert policy.matching.active
    assert policy.matching.enforced
    assert policy.matching.enforce_at == t1
    assert policy.matching.grace_days == 7
    assert policy.matching.source_folder_id == ORG
    assert policy.every.active
    assert not policy.every.enforced
    assert policy.every.enforce_at == t2
    assert policy.every.grace_days == 10
    assert policy.every.source_folder_id == TEAM
    assert effective_mode(policy) == "every"


def test_the_earliest_enforce_at_per_level_decides() -> None:
    early, late = NOW - timedelta(days=1), NOW + timedelta(days=9)
    policy = resolve_glossary_policy(
        [row(ORG, "every", late, late, grace=3), row(TEAM, "every", early, early, grace=5)], NOW
    )
    assert policy.every.enforce_at == early
    assert policy.every.enforced
    assert policy.every.source_folder_id == TEAM
    assert policy.matching.enforce_at == early
    assert policy.matching.grace_days == 5


def test_a_weaker_child_row_never_lowers_the_effective_level() -> None:
    at = NOW - timedelta(days=2)
    policy = resolve_glossary_policy(
        [row(ORG, "every", at, at), row(TEAM, "matching", NOW + timedelta(days=30))], NOW
    )
    assert policy.every.active
    assert policy.every.enforced
    assert policy.matching.enforce_at == at
    assert effective_mode(policy) == "every"


def test_a_level_is_enforced_exactly_at_its_time() -> None:
    assert resolve_glossary_policy([row(ORG, "matching", NOW)], NOW).matching.enforced
    later = resolve_glossary_policy([row(ORG, "matching", NOW + timedelta(microseconds=1))], NOW)
    assert later.matching.active
    assert not later.matching.enforced
    assert effective_mode(later) == "matching"


def test_ties_are_broken_by_folder_id_so_the_answer_is_deterministic() -> None:
    a = resolve_glossary_policy(
        [row(TEAM, "matching", NOW, grace=1), row(ORG, "matching", NOW, grace=2)], NOW
    )
    b = resolve_glossary_policy(
        [row(ORG, "matching", NOW, grace=2), row(TEAM, "matching", NOW, grace=1)], NOW
    )
    assert a == b
    assert a.matching.source_folder_id == ORG
