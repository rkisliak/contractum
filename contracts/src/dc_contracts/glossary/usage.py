"""The where-used index of glossary bindings and its reads (BIND-05, IMPC-01, IMPC-04, IMPC-05).

``index_term_bindings`` writes one ``contract_term_binding`` row per binding of the version being
published, inside the publish transaction (step (g5) of ``versions.publish_draft``), with the
version each binding resolved to under the publish lock (``glossary.facts.recheck_term_facts``
ran just before). The rows are derived from the audited publish and never change afterwards.

The reads never count. Every list is a keyset page by contract id whose WHERE clause holds the
caller's folder scope (``search.scope_clause``), so a contract the caller may not read never
reaches Python and nothing reveals how many there are:

* ``where_used_page``: the contracts whose published versions bind a term, each with its newest
  binding version and at most :data:`MAX_OLDER_VERSIONS` older ones (``more_versions`` says
  whether there are more);
* ``version_meanings``: every binding of one version with the version it resolved to at publish
  (``recorded``), or resolved now for a version with no index rows, and the term's current state;
* ``glossary_updates_for_contract`` and ``glossary_updates_page``: the bindings of a contract's
  Latest (else its newest published) version whose term was deprecated or moved to a newer major.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from dc_auth.authorizer import FolderScope
from dc_odcs import TermBinding, extract_term_bindings, string_at, term_fact_key
from sqlalchemy import ColumnElement, and_, any_, func, insert, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from dc_contracts.glossary.facts import TermFacts, chain_of, facts_for_bindings
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermVersion
from dc_contracts.glossary.visibility import TermScopes, is_term_visible
from dc_contracts.models import Contract, ContractTermBinding, ContractVersion
from dc_contracts.search import encode_cursor, scope_clause

# The longest column name copied into the index; a longer one is cut (display only).
MAX_COLUMN_NAME_CHARS = 512


def binding_rows(
    contract: Contract,
    version: ContractVersion,
    document: Any,
    facts: TermFacts,
    *,
    actor: str,
    backfilled: bool = False,
) -> list[dict[str, Any]]:
    """The index rows for ``facts.bindings`` (pure; the migration backfill uses it too)."""
    rows: list[dict[str, Any]] = []
    for binding in facts.bindings:
        fact = facts.facts.get(term_fact_key(binding.term_id, binding.major), {})
        version_text = fact.get("version")
        name = string_at(document, f"{binding.property_pointer}/name")
        rows.append(
            {
                "contract_id": contract.id,
                "version_id": version.id,
                "folder_id": contract.folder_id,
                "ancestor_ids": list(contract.ancestor_ids),
                "organization_id": contract.organization_id,
                "term_id": binding.term_id,
                "term_major": binding.major,
                "resolved_version": version_text if isinstance(version_text, str) else None,
                "pointer": binding.pointer,
                "property_pointer": binding.property_pointer,
                "column_name": None if name is None else name[:MAX_COLUMN_NAME_CHARS],
                "backfilled": backfilled,
                "created_by": actor,
                "updated_by": actor,
            }
        )
    return rows


async def index_term_bindings(
    session: AsyncSession,
    contract: Contract,
    version: ContractVersion,
    facts: TermFacts,
    *,
    actor: str,
) -> None:
    """Record one row per binding of ``version`` (one batched insert; nothing for no bindings)."""
    rows = binding_rows(contract, version, version.document, facts, actor=actor)
    if rows:
        await session.execute(insert(ContractTermBinding), rows)


# -- reads -----------------------------------------------------------------------------------------

# Contracts per where-used page by default, and the most a caller may ask for.
WHERE_USED_PAGE_SIZE = 50
MAX_WHERE_USED_PAGE_SIZE = 100
# Older binding versions listed per contract after its newest one.
MAX_OLDER_VERSIONS = 20
# Contracts per glossary-updates page.
UPDATES_PAGE_SIZE = 50
PUBLISHED = "published"


@dataclass(frozen=True)
class BoundColumn:
    """One bound column of a version: its property, the binding entry and the pinned major."""

    pointer: str
    binding_pointer: str
    column: str | None
    major: int
    resolved_version: str | None


@dataclass(frozen=True)
class UsageVersion:
    version_id: uuid.UUID
    semver: str
    columns: tuple[BoundColumn, ...]


@dataclass(frozen=True)
class OlderVersion:
    version_id: uuid.UUID
    semver: str
    majors: tuple[int, ...]


@dataclass(frozen=True)
class UsageContract:
    contract_id: uuid.UUID
    odcs_id: str
    folder_id: uuid.UUID
    name: str | None
    newest: UsageVersion
    older: tuple[OlderVersion, ...]
    more_versions: bool


@dataclass(frozen=True)
class UsagePage:
    items: list[UsageContract]
    next_cursor: str | None


def _contract_scope(scope: FolderScope) -> ColumnElement[bool] | None:
    return scope_clause(scope, folder_col=Contract.folder_id, ancestors_col=Contract.ancestor_ids)


def _page_ids(found: Sequence[uuid.UUID], limit: int) -> tuple[list[uuid.UUID], str | None]:
    """The first ``limit`` ids and the cursor after them (``limit + 1`` were asked for)."""
    ids = list(found[:limit])
    return ids, encode_cursor(ids[-1]) if len(found) > limit and ids else None


async def where_used_page(
    session: AsyncSession,
    term_id: uuid.UUID,
    scope: FolderScope,
    cursor: uuid.UUID | None,
    limit: int = WHERE_USED_PAGE_SIZE,
) -> UsagePage:
    """One page of the contracts in ``scope`` whose published versions bind ``term_id``.

    Two statements: the page's contract ids (scope, published versions and live contracts in the
    WHERE clause), then their binding rows ranked per contract, newest version first, cut at
    :data:`MAX_OLDER_VERSIONS` + 2 versions so ``more_versions`` needs no count.
    """
    visible = _contract_scope(scope)
    if visible is None:
        return UsagePage([], None)
    where: list[ColumnElement[bool]] = [
        ContractTermBinding.term_id == term_id,
        ContractVersion.state == PUBLISHED,
        Contract.deleted_at.is_(None),
        visible,
    ]
    if cursor is not None:
        where.append(ContractTermBinding.contract_id > cursor)
    found = (
        (
            await session.execute(
                select(ContractTermBinding.contract_id)
                .join(Contract, Contract.id == ContractTermBinding.contract_id)
                .join(ContractVersion, ContractVersion.id == ContractTermBinding.version_id)
                .where(*where)
                .group_by(ContractTermBinding.contract_id)
                .order_by(ContractTermBinding.contract_id)
                .limit(limit + 1)
            )
        )
        .scalars()
        .all()
    )
    ids, next_cursor = _page_ids(found, limit)
    if not ids:
        return UsagePage([], None)
    rank = (
        func.dense_rank()
        .over(
            partition_by=ContractTermBinding.contract_id,
            order_by=(
                ContractVersion.published_at.desc(),
                ContractVersion.version_no.desc(),
                ContractVersion.id.desc(),
            ),
        )
        .label("rank")
    )
    ranked = (
        select(
            ContractTermBinding.id.label("binding_id"),
            ContractTermBinding.contract_id,
            ContractTermBinding.version_id,
            ContractTermBinding.term_major,
            ContractTermBinding.resolved_version,
            ContractTermBinding.pointer,
            ContractTermBinding.property_pointer,
            ContractTermBinding.column_name,
            ContractVersion.semver,
            ContractVersion.name,
            rank,
        )
        .join(ContractVersion, ContractVersion.id == ContractTermBinding.version_id)
        .where(
            ContractTermBinding.term_id == term_id,
            ContractTermBinding.contract_id.in_(ids),
            ContractVersion.state == PUBLISHED,
        )
        .subquery()
    )
    rows = (
        await session.execute(
            select(ranked, Contract.odcs_id, Contract.folder_id)
            .join(Contract, Contract.id == ranked.c.contract_id)
            .where(ranked.c.rank <= MAX_OLDER_VERSIONS + 2)
            .order_by(ranked.c.contract_id, ranked.c.rank, ranked.c.binding_id)
        )
    ).mappings()
    grouped: dict[uuid.UUID, list[Any]] = {}
    for row in rows:
        grouped.setdefault(row["contract_id"], []).append(row)
    return UsagePage([_usage_contract(grouped[i]) for i in ids if i in grouped], next_cursor)


def _usage_contract(rows: Sequence[Any]) -> UsageContract:
    newest_rows = [row for row in rows if row["rank"] == 1]
    first = newest_rows[0]
    older: dict[uuid.UUID, tuple[str, set[int]]] = {}
    for row in rows:
        if 1 < row["rank"] <= MAX_OLDER_VERSIONS + 1:
            older.setdefault(row["version_id"], (row["semver"], set()))[1].add(row["term_major"])
    return UsageContract(
        contract_id=first["contract_id"],
        odcs_id=first["odcs_id"],
        folder_id=first["folder_id"],
        name=first["name"],
        newest=UsageVersion(
            version_id=first["version_id"],
            semver=first["semver"],
            columns=tuple(
                BoundColumn(
                    pointer=row["property_pointer"],
                    binding_pointer=row["pointer"],
                    column=row["column_name"],
                    major=row["term_major"],
                    resolved_version=row["resolved_version"],
                )
                for row in newest_rows
            ),
        ),
        older=tuple(
            OlderVersion(version_id, semver, tuple(sorted(majors)))
            for version_id, (semver, majors) in older.items()
        ),
        more_versions=any(row["rank"] > MAX_OLDER_VERSIONS + 1 for row in rows),
    )


# -- meanings of one version -----------------------------------------------------------------------


@dataclass(frozen=True)
class BoundMeaning:
    """One binding of a version; the four text fields only for a term the caller may read."""

    pointer: str
    binding_pointer: str
    column: str | None
    term_id: str
    major: int
    version: str | None
    recorded: bool
    state: str
    available: bool
    name: str | None = None
    meaning: str | None = None
    logical_type: str | None = None
    classification: str | None = None


def _minor_of(version: str | None, major: int) -> int | None:
    if version is None:
        return None
    head, _, minor = version.partition(".")
    if head != str(major) or not minor.isdigit():
        return None
    return int(minor)


async def _recorded_versions(session: AsyncSession, version_id: uuid.UUID) -> dict[str, str | None]:
    """The version each binding pointer resolved to at publish, from the index."""
    rows = await session.execute(
        select(ContractTermBinding.pointer, ContractTermBinding.resolved_version).where(
            ContractTermBinding.version_id == version_id
        )
    )
    return {row.pointer: row.resolved_version for row in rows.all()}


async def _readable_terms(
    session: AsyncSession,
    term_ids: Sequence[uuid.UUID],
    chain: Sequence[uuid.UUID],
    load_scopes: Callable[[], Awaitable[TermScopes]],
) -> set[uuid.UUID]:
    """The bound terms of the chain the caller may read; the scopes are loaded only if any."""
    found = await session.execute(
        select(GlossaryTerm).where(GlossaryTerm.id.in_(term_ids), GlossaryTerm.folder_id.in_(chain))
    )
    terms = {term.id: term for term in found.scalars()}
    if not terms:
        return set()
    scopes = await load_scopes()
    return {term_id for term_id, term in terms.items() if is_term_visible(term, scopes)}


async def _version_texts(
    session: AsyncSession, wanted: set[tuple[uuid.UUID, int, int]]
) -> dict[tuple[uuid.UUID, int, int], Any]:
    """The text fields of each ``(term_id, major, minor)`` in ``wanted``."""
    if not wanted:
        return {}
    rows = await session.execute(
        select(
            GlossaryTermVersion.term_id,
            GlossaryTermVersion.major,
            GlossaryTermVersion.minor,
            GlossaryTermVersion.name,
            GlossaryTermVersion.meaning,
            GlossaryTermVersion.logical_type,
            GlossaryTermVersion.classification,
        ).where(
            tuple_(
                GlossaryTermVersion.term_id,
                GlossaryTermVersion.major,
                GlossaryTermVersion.minor,
            ).in_(sorted(wanted, key=str))
        )
    )
    return {(row.term_id, row.major, row.minor): row for row in rows}


type _Resolved = tuple[TermBinding, str | None, bool, Mapping[str, Any]]


def _resolve_versions(
    bindings: Sequence[TermBinding],
    facts: Mapping[str, Mapping[str, Any]],
    recorded: Mapping[str, str | None],
) -> list[_Resolved]:
    """Per binding: the version it resolved to, whether the index recorded it, and its facts."""
    resolved: list[_Resolved] = []
    for binding in bindings:
        fact = facts.get(term_fact_key(binding.term_id, binding.major), {})
        if recorded and binding.pointer in recorded:
            resolved.append((binding, recorded[binding.pointer], True, fact))
        else:
            current = fact.get("version")
            resolved.append((binding, current if isinstance(current, str) else None, False, fact))
    return resolved


def _bound_meaning(
    document: Any, item: _Resolved, texts: Mapping[tuple[uuid.UUID, int, int], Any]
) -> BoundMeaning:
    """The answer for one binding; the text fields only for a version that was loaded."""
    binding, text, was_recorded, fact = item
    minor = _minor_of(text, binding.major)
    found = None if minor is None else texts.get((uuid.UUID(binding.term_id), binding.major, minor))
    column = string_at(document, f"{binding.property_pointer}/name")
    return BoundMeaning(
        pointer=binding.property_pointer,
        binding_pointer=binding.pointer,
        column=None if column is None else column[:MAX_COLUMN_NAME_CHARS],
        term_id=binding.term_id,
        major=binding.major,
        version=text,
        recorded=was_recorded,
        state=str(fact.get("state", "not_found")),
        available=found is not None,
        name=None if found is None else found.name,
        meaning=None if found is None else found.meaning,
        logical_type=None if found is None else found.logical_type,
        classification=None if found is None else found.classification,
    )


async def version_meanings(
    session: AsyncSession,
    contract: Contract,
    version: ContractVersion,
    load_scopes: Callable[[], Awaitable[TermScopes]],
) -> list[BoundMeaning]:
    """Every binding of ``version`` in document order with its meaning where the caller may read.

    The version a binding resolved to comes from the index (``recorded``); a version without
    index rows is resolved now in the contract folder's chain. ``state`` is the term's state for
    the pinned major today (``glossary.facts``). ``load_scopes`` is only awaited when a bound term
    exists in the chain, so a version without bindings costs no identity call.
    """
    document = version.document
    bindings = extract_term_bindings(document, max_bindings=sys.maxsize)
    if not bindings:
        return []
    recorded = await _recorded_versions(session, version.id)
    chain = chain_of(contract.ancestor_ids, contract.folder_id)
    facts = await facts_for_bindings(session, bindings, chain)
    readable = await _readable_terms(session, facts.term_ids, chain, load_scopes)
    resolved = _resolve_versions(bindings, facts.facts, recorded)
    wanted = {
        (uuid.UUID(binding.term_id), binding.major, minor)
        for binding, text, _, _ in resolved
        if uuid.UUID(binding.term_id) in readable
        and (minor := _minor_of(text, binding.major)) is not None
    }
    texts = await _version_texts(session, wanted)
    return [_bound_meaning(document, item, texts) for item in resolved]


# -- glossary updates for contract owners ----------------------------------------------------------


@dataclass(frozen=True)
class GlossaryUpdate:
    """A bound term that moved on: deprecated, or its current major is above the pinned one."""

    term_id: uuid.UUID
    name: str | None
    pinned_major: int
    current_major: int | None
    state: str


@dataclass(frozen=True)
class ContractUpdates:
    contract_id: uuid.UUID
    odcs_id: str
    folder_id: uuid.UUID
    version_id: uuid.UUID
    semver: str | None
    name: str | None
    updates: tuple[GlossaryUpdate, ...]


@dataclass(frozen=True)
class UpdatesPage:
    items: list[ContractUpdates]
    next_cursor: str | None


def _owner_version_id() -> ColumnElement[uuid.UUID]:
    """The version whose bindings an owner is told about: the Latest, else the newest published."""
    newest = (
        select(ContractVersion.id)
        .where(ContractVersion.contract_id == Contract.id, ContractVersion.state == PUBLISHED)
        .order_by(ContractVersion.published_at.desc(), ContractVersion.version_no.desc())
        .limit(1)
        .correlate(Contract)
        .scalar_subquery()
    )
    return func.coalesce(Contract.latest_version_id, newest)


def _update_rows(where: Sequence[ColumnElement[bool]]) -> Any:
    """The moved-on bindings of the owner version of every live contract matching ``where``.

    Only a term in the contract folder's chain counts (the one a binding resolves to).
    """
    current = aliased(GlossaryTermVersion)
    return (
        select(
            Contract.id.label("contract_id"),
            ContractTermBinding.version_id,
            ContractTermBinding.term_id,
            ContractTermBinding.term_major,
            GlossaryTerm.state.label("term_state"),
            current.major.label("current_major"),
        )
        .select_from(Contract)
        .join(ContractTermBinding, ContractTermBinding.version_id == _owner_version_id())
        .join(
            GlossaryTerm,
            and_(
                GlossaryTerm.id == ContractTermBinding.term_id,
                or_(
                    GlossaryTerm.folder_id == Contract.folder_id,
                    GlossaryTerm.folder_id == any_(Contract.ancestor_ids),
                ),
            ),
        )
        .outerjoin(current, current.id == GlossaryTerm.current_version_id)
        .where(
            Contract.deleted_at.is_(None),
            or_(GlossaryTerm.state == "deprecated", current.major > ContractTermBinding.term_major),
            *where,
        )
    )


async def _updates_for(
    session: AsyncSession,
    contract_ids: Sequence[uuid.UUID],
    load_scopes: Callable[[], Awaitable[TermScopes]],
) -> list[ContractUpdates]:
    if not contract_ids:
        return []
    statement = _update_rows([Contract.id.in_(list(contract_ids))]).subquery()
    rows = (
        await session.execute(
            select(statement)
            .distinct()
            .order_by(statement.c.contract_id, statement.c.term_id, statement.c.term_major)
        )
    ).all()
    if not rows:
        return []
    term_ids = sorted({row.term_id for row in rows})
    terms = {
        term.id: term
        for term in (
            await session.execute(select(GlossaryTerm).where(GlossaryTerm.id.in_(term_ids)))
        ).scalars()
    }
    scopes = await load_scopes()
    names = {term_id: t.name for term_id, t in terms.items() if is_term_visible(t, scopes)}
    heads = {
        row.id: row
        for row in (
            await session.execute(
                select(
                    Contract.id,
                    Contract.odcs_id,
                    Contract.folder_id,
                    ContractVersion.id.label("version_id"),
                    ContractVersion.semver,
                    ContractVersion.name,
                )
                .join(ContractVersion, ContractVersion.id == _owner_version_id())
                .where(Contract.id.in_(list(contract_ids)))
            )
        ).all()
    }
    grouped: dict[uuid.UUID, list[GlossaryUpdate]] = {}
    for row in rows:
        grouped.setdefault(row.contract_id, []).append(
            GlossaryUpdate(
                term_id=row.term_id,
                name=names.get(row.term_id),
                pinned_major=row.term_major,
                current_major=row.current_major,
                state="deprecated" if row.term_state == "deprecated" else "superseded",
            )
        )
    return [
        ContractUpdates(
            contract_id=contract_id,
            odcs_id=heads[contract_id].odcs_id,
            folder_id=heads[contract_id].folder_id,
            version_id=heads[contract_id].version_id,
            semver=heads[contract_id].semver,
            name=heads[contract_id].name,
            updates=tuple(grouped[contract_id]),
        )
        for contract_id in contract_ids
        if contract_id in grouped and contract_id in heads
    ]


async def glossary_updates_for_contract(
    session: AsyncSession,
    contract_id: uuid.UUID,
    load_scopes: Callable[[], Awaitable[TermScopes]],
) -> list[GlossaryUpdate]:
    """The moved-on bindings of one contract (empty when nothing moved or nothing is published).

    A term name is given only where the caller may read the term.
    """
    found = await _updates_for(session, [contract_id], load_scopes)
    return list(found[0].updates) if found else []


async def glossary_updates_page(
    session: AsyncSession,
    scope: FolderScope,
    cursor: uuid.UUID | None,
    load_scopes: Callable[[], Awaitable[TermScopes]],
    limit: int = UPDATES_PAGE_SIZE,
) -> UpdatesPage:
    """One page of the contracts in ``scope`` with at least one moved-on binding (no count)."""
    visible = _contract_scope(scope)
    if visible is None:
        return UpdatesPage([], None)
    where = [visible]
    if cursor is not None:
        where.append(Contract.id > cursor)
    candidates = _update_rows(where).subquery()
    found = (
        (
            await session.execute(
                select(candidates.c.contract_id)
                .group_by(candidates.c.contract_id)
                .order_by(candidates.c.contract_id)
                .limit(limit + 1)
            )
        )
        .scalars()
        .all()
    )
    ids, next_cursor = _page_ids(found, limit)
    return UpdatesPage(await _updates_for(session, ids, load_scopes), next_cursor)


__all__ = [
    "MAX_COLUMN_NAME_CHARS",
    "MAX_OLDER_VERSIONS",
    "MAX_WHERE_USED_PAGE_SIZE",
    "UPDATES_PAGE_SIZE",
    "WHERE_USED_PAGE_SIZE",
    "BoundColumn",
    "ContractUpdates",
    "GlossaryUpdate",
    "BoundMeaning",
    "OlderVersion",
    "UpdatesPage",
    "UsageContract",
    "UsagePage",
    "UsageVersion",
    "binding_rows",
    "glossary_updates_for_contract",
    "glossary_updates_page",
    "index_term_bindings",
    "version_meanings",
    "where_used_page",
]
