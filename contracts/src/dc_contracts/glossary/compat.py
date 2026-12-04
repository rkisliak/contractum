"""The server's verdict on a change to an approved term: minor or breaking, and why.

Every change to an approved term is a new version that needs approval. The server decides the
smallest change type the change needs from ``RULES``, one entry per content field of a term
version; the approver may raise a minor change to breaking but never lower a breaking one.

- Breaking (a new major): the logical type, format, unit, classification level, the PII flag, and
  any allowed value added or removed. A contract column bound to the term could stop matching.
- Minor (a new minor): the name, meaning, synonyms, examples, related terms and the owner. A
  rename is minor.

List fields compare as sets, so reordering the same values is no change. ``lowered`` is true when
the classification moves to a lower level (``public < internal < confidential < restricted``) or
PII goes from yes to no; only a holder of ``glossary:approve-downgrade`` may approve such a
change. Reason codes are fixed strings the UI turns into copy; they never carry a value.

This is the term's own table, apart from the contract diff verdicts of ``dc_odcs.diff``. Pure: no
database, no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, Protocol

from dc_contracts.glossary.models import CLASSIFICATIONS

ChangeType = Literal["minor", "breaking"]

# From the lowest level to the highest: moving left is a downgrade.
CLASSIFICATION_ORDER: tuple[str, ...] = CLASSIFICATIONS
# From the smallest change to the largest: the approver may move right, never left.
CHANGE_ORDER: tuple[ChangeType, ...] = ("minor", "breaking")

# Content field of a term version -> the change type a change to it needs. Exactly one entry per
# content column of GlossaryTermVersion (contracts/tests/unit/test_glossary_compat.py pins it).
RULES: Mapping[str, ChangeType] = MappingProxyType(
    {
        "logical_type": "breaking",
        "format": "breaking",
        "unit": "breaking",
        "classification": "breaking",
        "pii": "breaking",
        "allowed_values": "breaking",
        "name": "minor",
        "meaning": "minor",
        "synonyms": "minor",
        "examples": "minor",
        "related_term_ids": "minor",
        "owner_type": "minor",
        "owner_id": "minor",
    }
)

# Fields compared as sets: the order of their values carries no meaning.
SET_FIELDS = frozenset({"allowed_values", "synonyms", "examples", "related_term_ids"})
# Fields that share one reason code.
_REASON_OF_FIELD: Mapping[str, str] = MappingProxyType(
    {
        "owner_type": "owner_changed",
        "owner_id": "owner_changed",
        "related_term_ids": "related_terms_changed",
    }
)
ALLOWED_VALUES_ADDED = "allowed_values_added"
ALLOWED_VALUES_REMOVED = "allowed_values_removed"


class TermFields(Protocol):
    """The content of a term version: a stored version row or a proposed ``TermContent``."""

    @property
    def classification(self) -> str: ...
    @property
    def pii(self) -> bool: ...
    @property
    def allowed_values(self) -> Sequence[str]: ...


class NoChange(ValueError):
    """The proposed content equals the base version: a proposal must change something."""


@dataclass(frozen=True)
class Classification:
    """The server's floor for a change: its type, the fixed reason codes and the downgrade flag."""

    change: ChangeType
    reason_codes: tuple[str, ...]
    lowered: bool
    changed_fields: tuple[str, ...]


def _as_set(value: object) -> frozenset[object]:
    return frozenset(value) if isinstance(value, (list, tuple, set, frozenset)) else frozenset()


def changed_fields(base: TermFields, proposed: TermFields) -> tuple[str, ...]:
    """The content fields whose value differs, in ``RULES`` order (list fields as sets)."""
    changed: list[str] = []
    for field in RULES:
        old, new = getattr(base, field), getattr(proposed, field)
        if field in SET_FIELDS:
            if _as_set(old) != _as_set(new):
                changed.append(field)
        elif old != new:
            changed.append(field)
    return tuple(changed)


def _reasons(field: str, base: TermFields, proposed: TermFields) -> list[str]:
    if field == "allowed_values":
        old, new = frozenset(base.allowed_values), frozenset(proposed.allowed_values)
        reasons: list[str] = []
        if new - old:
            reasons.append(ALLOWED_VALUES_ADDED)
        if old - new:
            reasons.append(ALLOWED_VALUES_REMOVED)
        return reasons
    return [_REASON_OF_FIELD.get(field, f"{field}_changed")]


def is_lowered(base: TermFields, proposed: TermFields) -> bool:
    """A lower classification level, or PII from yes to no."""
    lower_level = CLASSIFICATION_ORDER.index(proposed.classification) < CLASSIFICATION_ORDER.index(
        base.classification
    )
    return lower_level or (base.pii and not proposed.pii)


def classify(base: TermFields, proposed: TermFields) -> Classification:
    """The smallest change type that ``proposed`` needs over ``base``; ``NoChange`` if equal."""
    fields = changed_fields(base, proposed)
    if not fields:
        raise NoChange
    reasons: list[str] = []
    for field in fields:
        for reason in _reasons(field, base, proposed):
            if reason not in reasons:
                reasons.append(reason)
    change: ChangeType = (
        "breaking" if any(RULES[field] == "breaking" for field in fields) else "minor"
    )
    return Classification(
        change=change,
        reason_codes=tuple(reasons),
        lowered=is_lowered(base, proposed),
        changed_fields=fields,
    )


def is_at_least(chosen: ChangeType, floor: ChangeType) -> bool:
    """True when ``chosen`` is the floor or above it (the approver may raise, never lower)."""
    return CHANGE_ORDER.index(chosen) >= CHANGE_ORDER.index(floor)


def next_number(major: int, minor: int, change: ChangeType) -> tuple[int, int]:
    """The version after ``major.minor``: ``x.y+1`` for a minor change, ``x+1.0`` for breaking."""
    return (major + 1, 0) if change == "breaking" else (major, minor + 1)
