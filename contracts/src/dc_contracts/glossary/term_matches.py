"""Which glossary terms a contract's column names look like: the draft editor's hints.

**The rule.** A column matches a term when the column name's key equals one of the term's stored
keys (``glossary_term_key.key``: the name, a synonym or an abbreviation spelling built with the
term's own Organization list). The column key is ``dc_odcs.terms.normalise_name`` cut exactly like
the stored keys (``keys.term_key``), so both sides use the one shared normaliser. The match is
exact key equality, never a trigram or any other fuzzy comparison, because the publish gate of a
later release enforces the same match and the editor's warning must agree with it.

**What may match.** Approved and proposed terms the caller may read (``visible_terms_clause``),
in the contract's folder or a folder above it. Never a sibling or a folder below: a contract
resolves its terms upward only. A hidden term never shows, and the answer carries no count.

At most :data:`MAX_TERMS_PER_COLUMN` terms per column, approved before proposed, then name over
synonym over abbreviation, then the term's normalised name and id. ``more`` says when a column had
more matches than that.

**Bindings.** For each ``(term, major)`` a contract pins, :func:`resolve_binding_specs` answers the
spec the binding URL resolves to: the newest approved or superseded minor of that major (what
``GET /terms/{id}/versions/{major}`` answers; a deprecated term still resolves), or the proposal of
a never-approved term for a caller who reads proposals. A term the caller sees outside the chain is
``outside_chain`` with its name only. An unknown term, a hidden term and a major that was never
approved all answer the same ``not_available``, so the answer is no existence oracle.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Text, any_, case, func, literal, select, tuple_
from sqlalchemy.dialects.postgresql import ARRAY, distinct_on
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import BindParameter

from dc_contracts.glossary.keys import term_key
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermKey, GlossaryTermVersion
from dc_contracts.glossary.search import MEANING_PREVIEW_CHARS
from dc_contracts.glossary.service import RELEASED_VERSION_STATES
from dc_contracts.glossary.visibility import TermScopes, can_read_proposals, visible_terms_clause

MAX_MATCH_COLUMNS = 1000
MAX_MATCH_COLUMN_CHARS = 512
MAX_TERMS_PER_COLUMN = 5
# Terms a column may look like: approved ones and open proposals.
MATCH_STATES = ("approved", "proposed")

# Term states a binding may resolve in: a deprecated term keeps resolving.
BINDING_STATES = ("approved", "deprecated", "proposed")

MatchKind = Literal["name", "synonym", "abbreviation"]
BindingStatus = Literal["resolved", "outside_chain", "not_available"]

_STATE_RANK = {"approved": 0, "proposed": 1}
_KIND_RANK = {"name": 0, "synonym": 1, "abbreviation": 2}


@dataclass(frozen=True)
class MatchedTerm:
    """A visible term a column looks like, with its head version's summary."""

    term_id: uuid.UUID
    name: str
    state: str
    major: int
    matched_on: MatchKind
    meaning_preview: str
    logical_type: str
    classification: str


@dataclass(frozen=True)
class ColumnMatch:
    """The terms one column looks like, best first; ``more`` when some were left out."""

    column: str
    terms: tuple[MatchedTerm, ...]
    more: bool


@dataclass(frozen=True)
class KeyHit:
    """One stored key row that equals a column key, joined to its term and head version."""

    key: str
    name_key: str
    term: MatchedTerm


def column_keys(columns: Iterable[str]) -> dict[str, list[str]]:
    """The key of each column name, with the distinct column names that share it, in order.

    A name whose key is empty (only separators) is skipped: it can match nothing.
    """
    keys: dict[str, list[str]] = {}
    for column in columns:
        key = term_key(column)
        if not key:
            continue
        names = keys.setdefault(key, [])
        if column not in names:
            names.append(column)
    return keys


def _rank(hit: KeyHit) -> tuple[int, int, str, uuid.UUID]:
    return (
        _STATE_RANK.get(hit.term.state, len(_STATE_RANK)),
        _KIND_RANK[hit.term.matched_on],
        hit.name_key,
        hit.term.term_id,
    )


def group_matches(
    columns: Sequence[str], keys: dict[str, list[str]], hits: Iterable[KeyHit]
) -> list[ColumnMatch]:
    """Rank and trim the key hits per column, in the order the columns were sent.

    A term reached by two key rows of one key keeps its best kind. Columns with no match are left
    out.
    """
    best: dict[str, dict[uuid.UUID, KeyHit]] = {}
    for hit in hits:
        per_term = best.setdefault(hit.key, {})
        known = per_term.get(hit.term.term_id)
        if known is None or _rank(hit) < _rank(known):
            per_term[hit.term.term_id] = hit
    ranked = {key: sorted(per_term.values(), key=_rank) for key, per_term in best.items()}
    answer: list[ColumnMatch] = []
    seen: set[str] = set()
    for column in columns:
        key = term_key(column)
        if column in seen or key not in keys:
            continue
        seen.add(column)
        found = ranked.get(key)
        if not found:
            continue
        answer.append(
            ColumnMatch(
                column=column,
                terms=tuple(hit.term for hit in found[:MAX_TERMS_PER_COLUMN]),
                more=len(found) > MAX_TERMS_PER_COLUMN,
            )
        )
    return answer


def chain_literal(chain: Sequence[uuid.UUID]) -> BindParameter[list[uuid.UUID]]:
    """The chain as one bound uuid array, without repeats."""
    return literal(list(dict.fromkeys(chain)), ARRAY(PG_UUID(as_uuid=True)))


async def column_matches(
    session: AsyncSession,
    scopes: TermScopes,
    chain: Sequence[uuid.UUID],
    columns: Sequence[str],
) -> list[ColumnMatch]:
    """The visible approved or proposed terms of the chain each column name looks like.

    ``chain`` is the contract folder and every folder above it. One query reads, per column key,
    at most :data:`MAX_TERMS_PER_COLUMN` plus one key rows (the extra one sets ``more``), ranked
    like :func:`group_matches`. No query runs when the caller sees no term or no name has a key.
    """
    keys = column_keys(columns)
    visible = visible_terms_clause(scopes, MATCH_STATES)
    if visible is None or not keys or not chain:
        return []
    head_id = func.coalesce(GlossaryTerm.current_version_id, GlossaryTerm.latest_version_id)
    state_rank = case(
        *((GlossaryTerm.state == state, rank) for state, rank in _STATE_RANK.items()),
        else_=len(_STATE_RANK),
    )
    kind_rank = case(
        *((GlossaryTermKey.kind == kind, rank) for kind, rank in _KIND_RANK.items()),
        else_=len(_KIND_RANK),
    )
    position = (
        func.row_number()
        .over(
            partition_by=GlossaryTermKey.key,
            # "C" orders by code point, as Python compares the same strings.
            order_by=(state_rank, kind_rank, GlossaryTerm.name_key.collate("C"), GlossaryTerm.id),
        )
        .label("position")
    )
    ranked = (
        select(
            GlossaryTermKey.key.label("key"),
            GlossaryTermKey.kind.label("kind"),
            GlossaryTerm.id.label("term_id"),
            GlossaryTerm.name.label("name"),
            GlossaryTerm.name_key.label("name_key"),
            GlossaryTerm.state.label("state"),
            GlossaryTermVersion.major.label("major"),
            func.left(GlossaryTermVersion.meaning, MEANING_PREVIEW_CHARS).label("preview"),
            GlossaryTermVersion.logical_type.label("logical_type"),
            GlossaryTermVersion.classification.label("classification"),
            position,
        )
        .join(GlossaryTerm, GlossaryTerm.id == GlossaryTermKey.term_id)
        .join(GlossaryTermVersion, GlossaryTermVersion.id == head_id)
        .where(
            GlossaryTermKey.key == any_(literal(sorted(keys), ARRAY(Text))),
            GlossaryTerm.folder_id == any_(chain_literal(chain)),
            visible,
        )
        .subquery("ranked")
    )
    stmt = select(ranked).where(ranked.c.position <= MAX_TERMS_PER_COLUMN + 1)
    rows = (await session.execute(stmt)).all()
    hits = [
        KeyHit(
            key=row.key,
            name_key=row.name_key,
            term=MatchedTerm(
                term_id=row.term_id,
                name=row.name,
                state=row.state,
                major=row.major,
                matched_on=row.kind,
                meaning_preview=row.preview,
                logical_type=row.logical_type,
                classification=row.classification,
            ),
        )
        for row in rows
    ]
    return group_matches(columns, keys, hits)


@dataclass(frozen=True)
class BindingRef:
    """One pinned binding: a term id and the major its URL names."""

    term_id: uuid.UUID
    major: int


@dataclass(frozen=True)
class BindingSpec:
    """What one binding resolves to. Only ``resolved`` carries the spec; ``outside_chain``
    carries the name only; ``not_available`` carries nothing."""

    term_id: uuid.UUID
    major: int
    status: BindingStatus
    state: str | None = None
    version: str | None = None
    name: str | None = None
    meaning: str | None = None
    logical_type: str | None = None
    format: str | None = None
    classification: str | None = None
    allowed_values: tuple[str, ...] | None = None
    unit: str | None = None


def unique_bindings(bindings: Iterable[BindingRef]) -> list[BindingRef]:
    """The distinct bindings in the order they were first sent."""
    return list(dict.fromkeys(bindings))


def binding_spec(
    ref: BindingRef,
    term: GlossaryTerm | None,
    version: GlossaryTermVersion | None,
    *,
    in_chain: bool,
) -> BindingSpec:
    """Map one binding to its answer.

    ``term`` is the term only when the caller may see it; ``version`` is the version the pinned
    major resolves to, if any.
    """
    if term is None:
        return BindingSpec(ref.term_id, ref.major, "not_available")
    if not in_chain:
        return BindingSpec(ref.term_id, ref.major, "outside_chain", name=term.name)
    if version is None:
        return BindingSpec(ref.term_id, ref.major, "not_available")
    return BindingSpec(
        ref.term_id,
        ref.major,
        "resolved",
        state=term.state,
        version=f"{version.major}.{version.minor}",
        name=version.name,
        meaning=version.meaning,
        logical_type=version.logical_type,
        format=version.format,
        classification=version.classification,
        allowed_values=tuple(version.allowed_values),
        unit=version.unit,
    )


async def resolve_binding_specs(
    session: AsyncSession,
    scopes: TermScopes,
    chain: Sequence[uuid.UUID],
    bindings: Iterable[BindingRef],
) -> list[BindingSpec]:
    """The answer for each distinct binding, in the order sent.

    One query reads the visible terms among the ids, one the newest released minor per pinned
    ``(term, major)`` of the terms in the chain, and one the proposals of never-approved terms the
    caller may read proposals of (only when there are any).
    """
    refs = unique_bindings(bindings)
    if not refs:
        return []
    terms: dict[uuid.UUID, GlossaryTerm] = {}
    visible = visible_terms_clause(scopes, BINDING_STATES)
    if visible is not None:
        ids = sorted({ref.term_id for ref in refs})
        found = await session.execute(select(GlossaryTerm).where(GlossaryTerm.id.in_(ids), visible))
        terms = {term.id: term for term in found.scalars()}
    chain_ids = set(chain)
    in_chain = {term_id for term_id, term in terms.items() if term.folder_id in chain_ids}
    versions: dict[tuple[uuid.UUID, int], GlossaryTermVersion] = {}
    pairs = sorted({(ref.term_id, ref.major) for ref in refs if ref.term_id in in_chain})
    if pairs:
        released = (
            select(GlossaryTermVersion)
            .where(
                tuple_(GlossaryTermVersion.term_id, GlossaryTermVersion.major).in_(pairs),
                GlossaryTermVersion.state.in_(RELEASED_VERSION_STATES),
            )
            .ext(distinct_on(GlossaryTermVersion.term_id, GlossaryTermVersion.major))
            .order_by(
                GlossaryTermVersion.term_id,
                GlossaryTermVersion.major,
                GlossaryTermVersion.minor.desc(),
            )
        )
        for version in (await session.execute(released)).scalars():
            versions[(version.term_id, version.major)] = version
    proposal_ids = sorted(
        term.latest_version_id
        for term_id, term in terms.items()
        if term_id in in_chain
        and term.current_version_id is None
        and term.latest_version_id is not None
        and can_read_proposals(term, scopes)
    )
    if proposal_ids:
        proposals = select(GlossaryTermVersion).where(
            GlossaryTermVersion.id.in_(proposal_ids), GlossaryTermVersion.state == "proposed"
        )
        for version in (await session.execute(proposals)).scalars():
            versions.setdefault((version.term_id, version.major), version)
    return [
        binding_spec(
            ref,
            terms.get(ref.term_id),
            versions.get((ref.term_id, ref.major)),
            in_chain=ref.term_id in in_chain,
        )
        for ref in refs
    ]


__all__ = [
    "BINDING_STATES",
    "MATCH_STATES",
    "MAX_MATCH_COLUMNS",
    "MAX_MATCH_COLUMN_CHARS",
    "MAX_TERMS_PER_COLUMN",
    "BindingRef",
    "BindingSpec",
    "BindingStatus",
    "ColumnMatch",
    "KeyHit",
    "MatchKind",
    "MatchedTerm",
    "binding_spec",
    "chain_literal",
    "column_keys",
    "column_matches",
    "group_matches",
    "resolve_binding_specs",
    "unique_bindings",
]
