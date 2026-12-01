"""Name uniqueness over one folder chain for glossary terms.

**One chain, one meaning per name.** A folder chain is a folder with every folder above it and
every folder below it. Two approved terms in one chain never share a normalised name or synonym
(``glossary_term_key`` rows of kind ``name`` or ``synonym``; abbreviation spellings never count).
Sibling folders may reuse a name: Payments and Marketing can each define "Campaign". A deprecated
term no longer reserves its name or synonyms, because only approved terms are compared.

The check runs over the whole chain, whatever the caller may see: ``chain_conflicts`` reads the
rows straight from the database. What the caller learns from a conflict is decided by the service
(``dc_contracts.glossary.service``): a conflicting term is named only when the caller may see it.
Approval takes one transaction-scoped advisory lock per key before the check
(``lock_name_keys``), so two approvals that share a key run one after the other and the second one
sees the first one's committed rows.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    any_,
    cast,
    exists,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.keys import term_key
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermKey

# Key kinds that carry a term's meaning; abbreviation spellings never reserve a name.
MEANING_KINDS = ("name", "synonym")
# A name plus at most 20 synonyms gives at most 21 keys, so a conflict list stays this short.
MAX_CONFLICTS = 25
_LOCK_NAMESPACE = "dc.glossary.name:"


@dataclass(frozen=True)
class ConflictingTerm:
    """An approved term in the chain that already holds one of the keys."""

    id: uuid.UUID
    name: str
    folder_id: uuid.UUID
    ancestor_ids: tuple[uuid.UUID, ...]


def meaning_keys(name: str, synonyms: Iterable[str]) -> list[str]:
    """The distinct, non-empty keys of a name and its synonyms, sorted (the lock order)."""
    return sorted({key for key in (term_key(text) for text in (name, *synonyms)) if key})


def chain_clause(folder_id: uuid.UUID, ancestor_ids: Sequence[uuid.UUID]) -> ColumnElement[bool]:
    """Terms in the folder, in a folder above it, or in a folder below it.

    ``ancestor_ids`` is the folder's root-first chain including the folder itself, from identity's
    folder facts; a term below the folder carries the folder in its own ``ancestor_ids``.
    """
    above = literal(list(dict.fromkeys([*ancestor_ids, folder_id])), ARRAY(PG_UUID(as_uuid=True)))
    below = literal([folder_id], ARRAY(PG_UUID(as_uuid=True)))
    return or_(GlossaryTerm.folder_id == any_(above), GlossaryTerm.ancestor_ids.contains(below))


async def lock_name_keys(session: AsyncSession, keys: Sequence[str]) -> None:
    """Take one advisory lock per key until the transaction ends, in sorted order (no deadlock)."""
    for key in sorted(set(keys)):
        seed = cast(literal(0), BigInteger)
        lock_id = func.hashtextextended(literal(_LOCK_NAMESPACE + key), seed)
        await session.execute(select(func.pg_advisory_xact_lock(lock_id)))


async def chain_conflicts(
    session: AsyncSession,
    folder_id: uuid.UUID,
    ancestor_ids: Sequence[uuid.UUID],
    keys: Sequence[str],
    *,
    exclude_term_id: uuid.UUID | None = None,
) -> list[ConflictingTerm]:
    """Approved terms of the chain whose name or a synonym has one of ``keys``.

    Reads every folder of the chain, whatever the caller may see; ``exclude_term_id`` (the term
    being approved or changed) never conflicts with itself.
    """
    if not keys:
        return []
    holds_key = exists().where(
        GlossaryTermKey.term_id == GlossaryTerm.id,
        GlossaryTermKey.kind.in_(MEANING_KINDS),
        GlossaryTermKey.key.in_(list(keys)),
    )
    stmt = select(
        GlossaryTerm.id, GlossaryTerm.name, GlossaryTerm.folder_id, GlossaryTerm.ancestor_ids
    ).where(GlossaryTerm.state == "approved", chain_clause(folder_id, ancestor_ids), holds_key)
    if exclude_term_id is not None:
        stmt = stmt.where(GlossaryTerm.id != exclude_term_id)
    rows = (await session.execute(stmt.order_by(GlossaryTerm.id).limit(MAX_CONFLICTS))).all()
    return [
        ConflictingTerm(
            id=row.id, name=row.name, folder_id=row.folder_id, ancestor_ids=tuple(row.ancestor_ids)
        )
        for row in rows
    ]


__all__ = [
    "MAX_CONFLICTS",
    "MEANING_KINDS",
    "ConflictingTerm",
    "chain_clause",
    "chain_conflicts",
    "lock_name_keys",
    "meaning_keys",
]
