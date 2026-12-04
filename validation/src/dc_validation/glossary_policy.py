"""The effective mandatory glossary-binding switch of a folder chain (MAND-02, MAND-03).

A folder sets its switch to ``matching`` (an unbound column whose key equals an approved term's
name or synonym must be bound) or ``every`` (every column must be bound, which includes
``matching``). A switch applies to its folder and below, and the strongest level in the chain
wins: a lower folder's row can only add a level, never take one away. Per level, the earliest
``enforce_at`` in the chain decides when it blocks, and the row that holds it supplies the grace
for new matches (``grace_days``) and is named as the level's source.

Pure, like ``resolution.resolve_mandatory``: the caller passes the rows of the folder chain and
the database clock, and nothing here reads the clock or the database.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

PolicyMode = Literal["matching", "every"]
# Stronger levels later: a mode never lowers the effective level of an ancestor.
MODE_STRENGTH: dict[str, int] = {"matching": 1, "every": 2}


@dataclass(frozen=True)
class PolicyRow:
    """One folder's switch as stored (``models.GlossaryPolicy``)."""

    folder_id: uuid.UUID
    mode: PolicyMode
    matching_enforce_at: datetime
    every_enforce_at: datetime | None
    grace_days: int


@dataclass(frozen=True)
class LevelState:
    """One level of the effective switch: on or off, and from when it blocks."""

    active: bool
    enforced: bool
    enforce_at: datetime | None
    grace_days: int
    source_folder_id: uuid.UUID | None


INACTIVE = LevelState(
    active=False, enforced=False, enforce_at=None, grace_days=0, source_folder_id=None
)


@dataclass(frozen=True)
class EffectiveGlossaryPolicy:
    """Both levels of a folder's effective switch."""

    matching: LevelState
    every: LevelState

    @property
    def active(self) -> bool:
        return self.matching.active or self.every.active


NO_POLICY = EffectiveGlossaryPolicy(matching=INACTIVE, every=INACTIVE)


def _level(candidates: list[tuple[datetime, PolicyRow]], now: datetime) -> LevelState:
    if not candidates:
        return INACTIVE
    enforce_at, row = min(candidates, key=lambda pair: (pair[0], str(pair[1].folder_id)))
    return LevelState(
        active=True,
        enforced=enforce_at <= now,
        enforce_at=enforce_at,
        grace_days=row.grace_days,
        source_folder_id=row.folder_id,
    )


def resolve_glossary_policy(rows: Iterable[PolicyRow], now: datetime) -> EffectiveGlossaryPolicy:
    """The effective switch over ``rows`` (the switches of the folder and its ancestors).

    ``matching`` is active when any row is set (both modes include it), ``every`` when any row is
    ``every``. A level is enforced once its earliest ``enforce_at`` is ``<= now``.
    """
    matching: list[tuple[datetime, PolicyRow]] = []
    every: list[tuple[datetime, PolicyRow]] = []
    for row in rows:
        matching.append((row.matching_enforce_at, row))
        if row.mode == "every" and row.every_enforce_at is not None:
            every.append((row.every_enforce_at, row))
    return EffectiveGlossaryPolicy(matching=_level(matching, now), every=_level(every, now))


def effective_mode(policy: EffectiveGlossaryPolicy) -> PolicyMode | None:
    """The strongest active level, or None when no switch applies."""
    if policy.every.active:
        return "every"
    if policy.matching.active:
        return "matching"
    return None


__all__ = [
    "INACTIVE",
    "MODE_STRENGTH",
    "NO_POLICY",
    "EffectiveGlossaryPolicy",
    "LevelState",
    "PolicyMode",
    "PolicyRow",
    "effective_mode",
    "resolve_glossary_policy",
]
