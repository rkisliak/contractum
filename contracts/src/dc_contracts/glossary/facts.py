"""Structural facts about a document's glossary bindings, for validation runs (BIND-02, BIND-07).

Validation never calls contracts, so contracts resolves every binding of the document it is about
to validate and sends the answers with the run (``term_facts``), keyed by the canonical
``"<term uuid>/<major>"`` (``dc_odcs.term_fact_key``), never by the author's raw URL. Validation
maps each binding URL of the document back to that key.

The answers are structural, never scoped to the caller: a term counts when its folder is in the
contract folder's own chain (the folder and its ancestors, from identity's folder facts). Nothing
here takes a principal or calls identity, so two publishers with different grants get the same
facts and the same verdict for the same document. A term outside the chain answers exactly like an
unknown id (``not_found``), so the facts are never an existence oracle.

The states per distinct ``(term, major)``:

- ``approved``: the term is approved and the major is its current major; resolved to the newest
  released minor of that major (the current version).
- ``superseded``: an older major of an approved term that still has a released minor; resolved to
  the newest ``approved`` or ``superseded`` minor of that major.
- ``deprecated``: the term is deprecated; resolved to the newest released minor of the major.
- ``proposed``: a term that was never approved, bound at major 1. No spec fields.
- ``not_found``: everything else (unknown, outside the chain, rejected or withdrawn, no released
  minor of the major).

A resolved fact carries the term id, the major, the version (``"M.m"``), the state and the spec
fields a rule may compare (logical type, format, unit, classification, PII flag, allowed values).
Never the meaning, the examples or the synonyms, so reports and audit stay value-free.

All the distinct pairs of a document are answered by one set-based statement. Publish runs the
resolver again under its lock (``recheck_term_facts``): the bound ``glossary_term`` rows are locked
``FOR SHARE`` in id order, which waits for any approve or deprecate holding them ``FOR UPDATE``,
and any difference in ``(state, version)`` since the gate is a 409 ``glossary-changed``.

Matching keys for the mandatory-binding switch (MAND-01 to MAND-03) travel next to the facts as
``term_keys``: ``resolve_term_keys`` answers only the document's own column keys
(``dc_odcs.column_match_keys``) that equal a name or synonym key of an approved term in the same
chain, each with the earliest ``approved_since``. Never an abbreviation, a proposed or deprecated
term or a term outside the chain, so the keys reveal nothing beyond the facts. Facts and keys
share one wire budget (``TERM_WIRE_MAX_BYTES``).
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from dc_odcs import (
    MAX_TERM_BINDINGS,
    TERM_WIRE_MAX_BYTES,
    TermBinding,
    column_match_keys,
    extract_term_bindings,
    term_fact_key,
)
from sqlalchemy import Integer, and_, column, func, select, true, values
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.keys import BASE_KINDS
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermKey, GlossaryTermVersion
from dc_contracts.glossary.service import RELEASED_VERSION_STATES
from dc_contracts.models import ContractVersion

_NOT_FOUND = "not_found"
# The spec fields a fact carries for a resolved version; never meaning, examples or synonyms.
_SPEC_FIELDS = ("logical_type", "format", "unit", "classification", "pii", "allowed_values")


@dataclass(frozen=True)
class TermFacts:
    """The facts sent with a run, plus what a publish needs to re-check and index them.

    ``facts`` is keyed by ``term_fact_key``; ``bindings`` are the document's bindings in document
    order; ``term_ids`` are the distinct bound term ids in id order (the rows the publish locks);
    ``chain_ids`` is the folder chain the facts were resolved in (the re-check uses the same one);
    ``keys`` are the matching keys sent as ``term_keys`` (``resolve_term_keys``).
    """

    facts: dict[str, dict[str, Any]]
    bindings: tuple[TermBinding, ...] = ()
    term_ids: tuple[uuid.UUID, ...] = ()
    chain_ids: tuple[uuid.UUID, ...] = ()
    keys: dict[str, dict[str, str]] = field(default_factory=dict)


def chain_of(ancestor_ids: Sequence[uuid.UUID], folder_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
    """The contract folder's chain: its ancestors (root first) and the folder itself."""
    chain = list(ancestor_ids)
    if folder_id not in chain:
        chain.append(folder_id)
    return tuple(chain)


def wire_size(
    facts: dict[str, dict[str, Any]], keys: dict[str, dict[str, str]] | None = None
) -> int:
    """Bytes of ``{"term_facts": facts, "term_keys": keys}`` as the run request encodes them.

    ``ValidationClient.run`` sends ``json.dumps(payload)``: ASCII escapes and the default
    ``", "`` and ``": "`` separators. Measuring with compact separators would undercount a fact
    with many short allowed values by up to a quarter, past validation's slack. ``term_keys`` is
    sent (and counted) only when it is not empty.
    """
    payload: dict[str, Any] = {"term_facts": facts}
    if keys:
        payload["term_keys"] = keys
    return len(json.dumps(payload, ensure_ascii=True))


def within_budget(
    facts: dict[str, dict[str, Any]], keys: dict[str, dict[str, str]] | None = None
) -> bool:
    """Whether ``facts`` and ``keys`` fit ``dc_odcs.TERM_WIRE_MAX_BYTES`` and the key count cap."""
    if keys is not None and len(keys) > MAX_TERM_BINDINGS:
        return False
    return wire_size(facts, keys) <= TERM_WIRE_MAX_BYTES


def _pair_values(pairs: Sequence[tuple[uuid.UUID, int]]) -> Any:
    return values(
        column("term_id", PG_UUID(as_uuid=True)), column("major", Integer), name="bound"
    ).data(list(pairs))


async def _resolve_pairs(
    session: AsyncSession, pairs: Sequence[tuple[uuid.UUID, int]], chain: Sequence[uuid.UUID]
) -> dict[tuple[uuid.UUID, int], dict[str, Any]]:
    """One statement for every pair: the term head, its current major and the newest released
    minor of the bound major. A pair with no row is ``not_found``."""
    bound = _pair_values(pairs).alias("bound")
    current = GlossaryTermVersion.__table__.alias("current_version")
    released = (
        select(
            GlossaryTermVersion.major.label("major"),
            GlossaryTermVersion.minor.label("minor"),
            *(getattr(GlossaryTermVersion, name).label(name) for name in _SPEC_FIELDS),
        )
        .where(
            GlossaryTermVersion.term_id == bound.c.term_id,
            GlossaryTermVersion.major == bound.c.major,
            GlossaryTermVersion.state.in_(RELEASED_VERSION_STATES),
        )
        .order_by(GlossaryTermVersion.minor.desc())
        .limit(1)
        .lateral("released")
    )
    statement = (
        select(
            bound.c.term_id,
            bound.c.major.label("bound_major"),
            GlossaryTerm.state.label("term_state"),
            current.c.major.label("current_major"),
            released.c.minor,
            *(released.c[name] for name in _SPEC_FIELDS),
        )
        .select_from(bound)
        .join(
            GlossaryTerm,
            and_(GlossaryTerm.id == bound.c.term_id, GlossaryTerm.folder_id.in_(list(chain))),
        )
        .outerjoin(current, current.c.id == GlossaryTerm.current_version_id)
        .outerjoin(released, true())
    )
    out: dict[tuple[uuid.UUID, int], dict[str, Any]] = {}
    for row in (await session.execute(statement)).mappings():
        key = (row["term_id"], row["bound_major"])
        state = _state_of(row["term_state"], row["current_major"], key[1], row["minor"])
        fact: dict[str, Any] = {"state": state, "term_id": str(key[0]), "major": key[1]}
        if state not in (_NOT_FOUND, "proposed"):
            fact["version"] = f"{key[1]}.{row['minor']}"
            for name in _SPEC_FIELDS:
                value = row[name]
                fact[name] = list(value) if name == "allowed_values" else value
        out[key] = fact
    return out


def _state_of(term_state: str, current_major: int | None, major: int, minor: int | None) -> str:
    """The fact state of one bound major (pure; see the module docstring)."""
    if term_state == "proposed":
        return "proposed" if major == 1 else _NOT_FOUND
    if minor is None:
        return _NOT_FOUND
    if term_state == "deprecated":
        return "deprecated"
    if term_state != "approved" or current_major is None:
        return _NOT_FOUND
    if major == current_major:
        return "approved"
    return "superseded" if major < current_major else _NOT_FOUND


def _not_found(term_id: uuid.UUID, major: int) -> dict[str, Any]:
    return {"state": _NOT_FOUND, "term_id": str(term_id), "major": major}


async def facts_for_bindings(
    session: AsyncSession, bindings: Sequence[TermBinding], chain_ids: Sequence[uuid.UUID]
) -> TermFacts:
    """``TermFacts`` for already extracted bindings (the backfill and the re-check use it)."""
    pairs = sorted({(uuid.UUID(b.term_id), b.major) for b in bindings})
    if not pairs:
        return TermFacts(facts={}, bindings=tuple(bindings), chain_ids=tuple(chain_ids))
    found = await _resolve_pairs(session, pairs, chain_ids)
    facts = {
        term_fact_key(str(term_id), major): found.get((term_id, major))
        or _not_found(term_id, major)
        for term_id, major in pairs
    }
    return TermFacts(
        facts=facts,
        bindings=tuple(bindings),
        term_ids=tuple(sorted({term_id for term_id, _ in pairs})),
        chain_ids=tuple(chain_ids),
    )


async def resolve_term_keys(
    session: AsyncSession, document: Any, chain_ids: Sequence[uuid.UUID]
) -> dict[str, dict[str, str]]:
    """``{key: {"since": iso}}`` for the document's column keys an approved term in the chain has.

    One statement over ``glossary_term_key`` (kinds ``name`` and ``synonym`` only) joined to the
    approved terms whose folder is in ``chain_ids``; ``since`` is the earliest ``approved_since``
    of the key (ISO 8601). A key with no approval date is left out.
    """
    wanted = sorted({found.key for found in column_match_keys(document)})
    if not wanted or not chain_ids:
        return {}
    since = func.min(GlossaryTermKey.approved_since)
    rows = (
        await session.execute(
            select(GlossaryTermKey.key, since.label("since"))
            .join(GlossaryTerm, GlossaryTerm.id == GlossaryTermKey.term_id)
            .where(
                GlossaryTermKey.key.in_(wanted),
                GlossaryTermKey.kind.in_(BASE_KINDS),
                GlossaryTermKey.approved_since.is_not(None),
                GlossaryTermKey.version_id == GlossaryTerm.current_version_id,
                GlossaryTerm.state == "approved",
                GlossaryTerm.folder_id.in_(list(chain_ids)),
            )
            .group_by(GlossaryTermKey.key)
            .order_by(GlossaryTermKey.key)
        )
    ).all()
    return {row.key: {"since": row.since.isoformat()} for row in rows}


async def resolve_term_facts(
    session: AsyncSession, document: Any, chain_ids: Sequence[uuid.UUID]
) -> TermFacts:
    """The facts for every binding of ``document`` in the folder chain ``chain_ids``.

    No caller argument and no identity call: the verdict depends on the document and the
    contract's folder only. Raises ``dc_odcs.TooManyLinks`` for a document over the binding cap
    (the ingest gate refuses those before a run).
    """
    return await facts_for_bindings(session, extract_term_bindings(document), chain_ids)


def _comparable(facts: TermFacts) -> dict[str, tuple[Any, Any]]:
    return {key: (fact.get("state"), fact.get("version")) for key, fact in facts.facts.items()}


async def recheck_term_facts(
    session: AsyncSession,
    facts: TermFacts,
    chain_ids: Sequence[uuid.UUID] | None = None,
    *,
    document: Any = None,
) -> bool:
    """Lock the bound terms ``FOR SHARE`` in id order and recompute; True when nothing changed.

    ``chain_ids`` defaults to the chain the facts were resolved in.

    Glossary writers (approve, deprecate) hold the term row ``FOR UPDATE`` while they change it
    and its versions, so the lock waits for them; the fresh statement afterwards sees what they
    committed (READ COMMITTED). Two publishes binding the same term share the lock. Any difference
    in ``(state, version)`` counts, because the stored report and the where-used index must name
    the same versions.

    With ``document`` the matching keys are resolved again too: a term approved for one of its
    column names since the gate asked was not judged, so that counts as a change.
    """
    chain = facts.chain_ids if chain_ids is None else tuple(chain_ids)
    if document is not None:
        keys = await resolve_term_keys(session, document, chain)
        if keys.keys() - facts.keys.keys():
            return False
    if not facts.term_ids:
        return True
    await session.execute(
        select(GlossaryTerm.id)
        .where(GlossaryTerm.id.in_(list(facts.term_ids)))
        .order_by(GlossaryTerm.id)
        .with_for_update(read=True)
    )
    now = await facts_for_bindings(session, facts.bindings, chain)
    return _comparable(now) == _comparable(facts)


TermFactsResolver = Callable[[AsyncSession], Awaitable[TermFacts]]


def draft_term_resolver(
    contract_id: uuid.UUID, draft_id: uuid.UUID, chain_ids: Sequence[uuid.UUID]
) -> TermFactsResolver:
    """A resolver for the stored draft's bindings and matching keys, for a run's unlocked block."""
    chain = tuple(chain_ids)

    async def _resolve(session: AsyncSession) -> TermFacts:
        document = (
            await session.execute(
                select(ContractVersion.document).where(
                    ContractVersion.contract_id == contract_id,
                    ContractVersion.id == draft_id,
                )
            )
        ).scalar_one_or_none()
        if document is None:
            return TermFacts(facts={})
        facts = await resolve_term_facts(session, document, chain)
        return copy.replace(facts, keys=await resolve_term_keys(session, document, chain))

    return _resolve


__all__ = [
    "TermFacts",
    "TermFactsResolver",
    "chain_of",
    "draft_term_resolver",
    "facts_for_bindings",
    "recheck_term_facts",
    "resolve_term_facts",
    "resolve_term_keys",
    "within_budget",
    "wire_size",
]
