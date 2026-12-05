"""Native findings of the mandatory glossary-binding switch (MAND-01 to MAND-05).

Contracts sends ``term_keys``: the document's own column keys that equal the name or synonym key
of an approved term in the contract folder's chain, each with the time an approved version of the
term first had it. This module turns them, the document and the folder chain's effective switch
(``glossary_policy``) into four platform findings (``source: native``, fixed texts, pointers
only, never a document value):

- ``glossary-binding-suggested`` (warning, never blocking): no switch applies and an unbound,
  not opted-out column matches a term (MAND-01).
- ``glossary-binding-required`` (error): under ``matching`` an unbound, not opted-out column that
  matches; under ``every`` every unbound, not opted-out column. It blocks once a level that asks
  for it is enforced and, for a match, once ``since + grace_days`` has passed too (MAND-02,
  MAND-03); until then it is ``mode: warn`` with the time it will block.
- ``glossary-binding-proposed`` (error): under a switch, a binding whose term is still proposed
  (MAND-05). It blocks once the switch is enforced.
- ``glossary-binding-optout`` (info): a column marked intentionally not bound (MAND-04).

A bound column never gets a switch finding: whether the binding resolves and conforms is the
``odcs-glossary`` rule set's job, which its ROOT pause controls independently of the switch.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Final

from dc_odcs import (
    TermBinding,
    column_match_keys,
    extract_term_bindings,
    is_opted_out,
    iter_properties,
)
from dc_odcs.pointer import string_at
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_validation.glossary_policy import EffectiveGlossaryPolicy, PolicyRow
from dc_validation.models import GlossaryPolicy
from dc_validation.report import ValidationFindingOut, native_finding

BINDING_SUGGESTED: Final = "glossary-binding-suggested"
BINDING_REQUIRED: Final = "glossary-binding-required"
BINDING_PROPOSED: Final = "glossary-binding-proposed"
BINDING_OPTOUT: Final = "glossary-binding-optout"
GLOSSARY_FINDING_CODES: Final = (
    BINDING_SUGGESTED,
    BINDING_REQUIRED,
    BINDING_PROPOSED,
    BINDING_OPTOUT,
)

SUGGESTED_MESSAGE: Final = (
    "The column name matches an approved glossary term. Bind the column to the term."
)
REQUIRED_MESSAGE: Final = (
    "This folder requires glossary bindings. Bind the column to an approved glossary term or mark"
    " it intentionally not bound."
)
PROPOSED_MESSAGE: Final = (
    "The column is bound to a proposed glossary term. This folder requires approved terms."
)
OPTOUT_MESSAGE: Final = "The column is marked intentionally not bound to a glossary term."


def json_path(pointer: str) -> str:
    """The JSONPath of a document pointer made of property names and list indexes."""
    path = "$"
    for segment in pointer.split("/")[1:]:
        path += f"[{segment}]" if segment.isdigit() else f".{segment}"
    return path


async def load_policy_rows(
    session: AsyncSession, folder_ids: Sequence[uuid.UUID]
) -> list[PolicyRow]:
    """The stored switches of ``folder_ids`` (a folder and its ancestors), in folder id order."""
    if not folder_ids:
        return []
    rows = (
        await session.execute(
            select(GlossaryPolicy)
            .where(GlossaryPolicy.folder_id.in_(list(folder_ids)))
            .order_by(GlossaryPolicy.folder_id)
        )
    ).scalars()
    return [policy_row(row) for row in rows]


def policy_row(row: GlossaryPolicy) -> PolicyRow:
    """The resolver's view of a stored switch."""
    return PolicyRow(
        folder_id=row.folder_id,
        mode="every" if row.mode == "every" else "matching",
        matching_enforce_at=row.matching_enforce_at,
        every_enforce_at=row.every_enforce_at,
        grace_days=row.grace_days,
    )


def _required(
    pointer: str, since: datetime | None, policy: EffectiveGlossaryPolicy, now: datetime
) -> ValidationFindingOut | None:
    """``glossary-binding-required`` for one unbound column, or None when no level asks for it."""
    block_at: list[datetime] = []
    every, matching = policy.every, policy.matching
    if every.active and every.enforce_at is not None:
        block_at.append(every.enforce_at)
    if since is not None and matching.active and matching.enforce_at is not None:
        block_at.append(max(matching.enforce_at, since + timedelta(days=matching.grace_days)))
    if not block_at:
        return None
    when = min(block_at)
    blocking = when <= now
    return native_finding(
        BINDING_REQUIRED,
        REQUIRED_MESSAGE,
        pointer,
        json_path(pointer),
        mode="enforce" if blocking else "warn",
        enforce_at=when,
        blocking=blocking,
    )


def _proposed_block_at(policy: EffectiveGlossaryPolicy) -> datetime | None:
    dates = [
        level.enforce_at
        for level in (policy.matching, policy.every)
        if level.active and level.enforce_at is not None
    ]
    return min(dates) if dates else None


def _unbound_finding(
    pointer: str,
    prop: Mapping[str, Any],
    since: datetime | None,
    policy: EffectiveGlossaryPolicy,
    now: datetime,
) -> ValidationFindingOut | None:
    """The finding of one column with no binding: opted out, required, or suggested."""
    if is_opted_out(prop):
        return native_finding(
            BINDING_OPTOUT,
            OPTOUT_MESSAGE,
            pointer,
            json_path(pointer),
            severity="info",
            mode="warn",
            blocking=False,
        )
    required = _required(pointer, since, policy, now)
    if required is not None or since is None:
        return required
    return native_finding(
        BINDING_SUGGESTED,
        SUGGESTED_MESSAGE,
        pointer,
        json_path(pointer),
        severity="warning",
        mode="warn",
        blocking=False,
    )


def _proposed_findings(
    document: Any,
    bindings: Sequence[TermBinding],
    refs_terms: Mapping[str, Any],
    policy: EffectiveGlossaryPolicy,
    now: datetime,
) -> list[ValidationFindingOut]:
    """One finding per binding to a term that is still only proposed, once the policy asks."""
    block_at = _proposed_block_at(policy)
    if block_at is None:
        return []
    blocking = block_at <= now
    findings: list[ValidationFindingOut] = []
    for binding in bindings:
        raw = string_at(document, binding.pointer)
        fact = refs_terms.get(raw) if raw is not None else None
        if isinstance(fact, Mapping) and fact.get("state") == "proposed":
            findings.append(
                native_finding(
                    BINDING_PROPOSED,
                    PROPOSED_MESSAGE,
                    binding.pointer,
                    json_path(binding.pointer),
                    mode="enforce" if blocking else "warn",
                    enforce_at=block_at,
                    blocking=blocking,
                )
            )
    return findings


def glossary_findings(
    document: Any,
    refs_terms: Mapping[str, Any],
    term_keys: Mapping[str, datetime],
    policy: EffectiveGlossaryPolicy,
    now: datetime,
) -> list[ValidationFindingOut]:
    """The switch findings of ``document``, in document order (see the module docstring).

    ``refs_terms`` is the run's ``refs.terms`` (facts keyed by the binding URL as written);
    ``term_keys`` maps a matching key to the time it was first approved. ``now`` is the database
    clock of the run.
    """
    bindings = extract_term_bindings(document)
    bound = {binding.property_pointer for binding in bindings}
    keys = {found.pointer: found.key for found in column_match_keys(document)}
    findings: list[ValidationFindingOut] = []
    for pointer, prop in iter_properties(document):
        name = prop.get("name")
        if pointer in bound or not isinstance(name, str) or not name:
            continue
        key = keys.get(pointer)
        since = term_keys.get(key) if key is not None else None
        found = _unbound_finding(pointer, prop, since, policy, now)
        if found is not None:
            findings.append(found)
    findings.extend(_proposed_findings(document, bindings, refs_terms, policy, now))
    return findings


__all__ = [
    "BINDING_OPTOUT",
    "BINDING_PROPOSED",
    "BINDING_REQUIRED",
    "BINDING_SUGGESTED",
    "GLOSSARY_FINDING_CODES",
    "glossary_findings",
    "json_path",
    "load_policy_rows",
    "policy_row",
]
