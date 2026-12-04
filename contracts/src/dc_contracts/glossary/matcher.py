"""Name uniqueness over one folder chain, and the near-duplicate warning, for glossary terms.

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

**Near-duplicates.** ``similar_terms`` lists up to five terms the caller may see in the chain
(the folder, the folders above it and the visible folders below it) whose name or a synonym equals
or resembles the given name, by trigram similarity at 0.5 (set for the read transaction only). Each
row says why it matched (``same_name``, ``synonym_of`` or ``similar_to``) and whether it blocks:
an exact match with an approved term is refused at approval, so the form shows it as an error.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Float,
    any_,
    case,
    cast,
    exists,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import ARRAY, distinct_on
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.keys import term_key
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermKey
from dc_contracts.glossary.visibility import TermScopes, visible_terms_clause

# Key kinds that carry a term's meaning; abbreviation spellings never reserve a name.
MEANING_KINDS = ("name", "synonym")
# A name plus at most 20 synonyms gives at most 21 keys, so a conflict list stays this short.
MAX_CONFLICTS = 25
SIMILAR_LIMIT = 5
# Trigrams need three characters; a shorter name gets no warning.
MIN_SIMILAR_CHARS = 3
SIMILARITY_THRESHOLD = "0.5"
_TRGM_SETTING = "pg_trgm.similarity_threshold"
# Terms a proposer should know about: approved ones and other open proposals.
SIMILAR_STATES = ("approved", "proposed")
_LOCK_NAMESPACE = "dc.glossary.name:"

NearDuplicateReason = Literal["same_name", "synonym_of", "similar_to"]


@dataclass(frozen=True)
class ConflictingTerm:
    """An approved term in the chain that already holds one of the keys."""

    id: uuid.UUID
    name: str
    folder_id: uuid.UUID
    ancestor_ids: tuple[uuid.UUID, ...]


@dataclass(frozen=True)
class NearDuplicate:
    """A visible term that resembles a name, why, and whether approval would refuse the name."""

    term_id: uuid.UUID
    name: str
    folder_id: uuid.UUID
    state: str
    reason: NearDuplicateReason
    blocking: bool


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


def _reason(kind: str, exact: bool) -> NearDuplicateReason:
    if not exact:
        return "similar_to"
    return "same_name" if kind == "name" else "synonym_of"


async def similar_terms(
    session: AsyncSession,
    scopes: TermScopes,
    name: str,
    folder_id: uuid.UUID,
    ancestor_ids: Sequence[uuid.UUID],
    *,
    exclude_term_id: uuid.UUID | None = None,
) -> list[NearDuplicate]:
    """Up to five visible approved or proposed terms in the chain that resemble ``name``.

    Exact matches come first, then the most similar. A name below three characters, or one with no
    letter or digit, gets an empty list without a query.
    """
    key = term_key(name)
    if len(name.strip()) < MIN_SIMILAR_CHARS or not key:
        return []
    visible = visible_terms_clause(scopes, SIMILAR_STATES)
    if visible is None:
        return []
    # Transaction-local (third argument true): it ends with this read.
    await session.execute(select(func.set_config(_TRGM_SETTING, SIMILARITY_THRESHOLD, True)))
    exact = GlossaryTermKey.key == key
    similarity = cast(func.similarity(literal(key), GlossaryTermKey.key), Float)
    kind_rank = case((GlossaryTermKey.kind == "name", 0), else_=1)
    best = select(
        GlossaryTermKey.term_id.label("term_id"),
        GlossaryTermKey.kind.label("kind"),
        exact.label("exact"),
        similarity.label("similarity"),
    ).join(GlossaryTerm, GlossaryTerm.id == GlossaryTermKey.term_id)
    best = best.where(
        GlossaryTermKey.kind.in_(MEANING_KINDS),
        or_(exact, literal(key).op("%", is_comparison=True)(GlossaryTermKey.key)),
        chain_clause(folder_id, ancestor_ids),
        visible,
    )
    if exclude_term_id is not None:
        best = best.where(GlossaryTerm.id != exclude_term_id)
    # The best key row per term: an exact match, the name before a synonym, then the most similar.
    hits = (
        best.ext(distinct_on(GlossaryTermKey.term_id))
        .order_by(GlossaryTermKey.term_id, exact.desc(), kind_rank, similarity.desc())
        .subquery("hits")
    )
    stmt = (
        select(
            GlossaryTerm.id,
            GlossaryTerm.name,
            GlossaryTerm.folder_id,
            GlossaryTerm.state,
            hits.c.kind,
            hits.c.exact,
        )
        .join(hits, hits.c.term_id == GlossaryTerm.id)
        .order_by(
            hits.c.exact.desc(),
            hits.c.similarity.desc(),
            GlossaryTerm.name_key,
            GlossaryTerm.id,
        )
        .limit(SIMILAR_LIMIT)
    )
    rows = (await session.execute(stmt)).all()
    return [
        NearDuplicate(
            term_id=row.id,
            name=row.name,
            folder_id=row.folder_id,
            state=row.state,
            reason=_reason(row.kind, row.exact),
            blocking=bool(row.exact) and row.state == "approved",
        )
        for row in rows
    ]


__all__ = [
    "MAX_CONFLICTS",
    "MEANING_KINDS",
    "MIN_SIMILAR_CHARS",
    "SIMILAR_LIMIT",
    "SIMILAR_STATES",
    "ConflictingTerm",
    "NearDuplicate",
    "NearDuplicateReason",
    "chain_clause",
    "chain_conflicts",
    "lock_name_keys",
    "meaning_keys",
    "similar_terms",
]
