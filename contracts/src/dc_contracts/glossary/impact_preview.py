"""The impact preview of a glossary proposal for its approvers (IMPC-02, D-R9).

``impact_page`` pages through the candidates: live contracts with a Latest version whose folder
is the term's folder or below it and whose folder the caller's ``contract:read-published`` scope
covers, in contract id order after the cursor. The scope is in the WHERE clause, so a contract
the caller may not read never reaches Python, and nothing is counted (unlike ``impact.py``, which
counts hidden contracts for rule dry runs).

For each candidate on the page:

* a breaking proposal (computed or chosen) lists the Latest version's columns bound to the
  term's current major, from the where-used index;
* a proposal whose name and synonym keys add keys the current approved version lacks lists the
  Latest version's unbound, not opted-out columns whose matching key
  (``dc_odcs.column_match_keys``) is one of the added keys. A reserved generic name such as
  ``id`` matches only in its object-qualified form, like the binding switch.

Documents are the stored parsed Latest documents. They are matched in a worker thread after the
session is closed, at most :data:`IMPACT_PAGE_SIZE` per page, so a page never holds a database
connection while it works through author-controlled documents.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from dc_auth.authorizer import FolderScope
from dc_odcs import column_match_keys, extract_term_bindings, is_opted_out, iter_properties
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.keys import term_key
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermVersion
from dc_contracts.glossary.usage import MAX_COLUMN_NAME_CHARS
from dc_contracts.models import Contract, ContractTermBinding, ContractVersion
from dc_contracts.search import encode_cursor, scope_clause

# Candidate contracts per page; each page parses at most this many documents.
IMPACT_PAGE_SIZE = 25
BREAKING = "breaking"


@dataclass(frozen=True)
class ImpactColumn:
    """A column on the page: its property pointer, its name, and the bound major or the key."""

    pointer: str
    column: str | None
    major: int | None = None
    key: str | None = None


@dataclass(frozen=True)
class ImpactContract:
    contract_id: uuid.UUID
    odcs_id: str
    folder_id: uuid.UUID
    version_id: uuid.UUID
    semver: str | None
    name: str | None
    columns: tuple[ImpactColumn, ...]


@dataclass(frozen=True)
class ImpactPage:
    bound: list[ImpactContract]
    new_matches: list[ImpactContract]
    next_cursor: str | None


def is_breaking(proposal: GlossaryTermVersion) -> bool:
    """Whether the proposal's computed or chosen change is breaking."""
    return BREAKING in (proposal.computed_change, proposal.change_type)


def version_keys(version: GlossaryTermVersion) -> frozenset[str]:
    """The matching keys of a version's name and synonyms (never abbreviation spellings)."""
    keys = {term_key(version.name), *(term_key(synonym) for synonym in version.synonyms)}
    return frozenset(key for key in keys if key)


def added_keys(
    proposal: GlossaryTermVersion, current: GlossaryTermVersion | None
) -> frozenset[str]:
    """The name and synonym keys the proposal adds to the current approved version."""
    return version_keys(proposal) - (version_keys(current) if current is not None else frozenset())


def _matched_columns(document: Any, keys: frozenset[str]) -> tuple[ImpactColumn, ...]:
    """The unbound, not opted-out columns of one document whose matching key is in ``keys``."""
    bound = {
        binding.property_pointer
        for binding in extract_term_bindings(document, max_bindings=sys.maxsize)
    }
    properties = dict(iter_properties(document))
    columns: list[ImpactColumn] = []
    for found in column_match_keys(document):
        if found.key not in keys or found.pointer in bound:
            continue
        prop = properties.get(found.pointer)
        if prop is None or is_opted_out(prop):
            continue
        name = prop.get("name")
        columns.append(
            ImpactColumn(
                pointer=found.pointer,
                column=name[:MAX_COLUMN_NAME_CHARS] if isinstance(name, str) else None,
                key=found.key,
            )
        )
    return tuple(columns)


def new_matches(
    documents: Mapping[uuid.UUID, Any], keys: frozenset[str]
) -> dict[uuid.UUID, tuple[ImpactColumn, ...]]:
    """Per version, the unbound, not opted-out columns whose matching key is in ``keys`` (pure)."""
    out: dict[uuid.UUID, tuple[ImpactColumn, ...]] = {}
    for version_id, document in documents.items():
        columns = _matched_columns(document, keys)
        if columns:
            out[version_id] = columns
    return out


async def impact_page(
    session: AsyncSession,
    term: GlossaryTerm,
    proposal: GlossaryTermVersion,
    current: GlossaryTermVersion | None,
    scope: FolderScope,
    cursor: uuid.UUID | None,
    page_size: int = IMPACT_PAGE_SIZE,
) -> ImpactPage:
    """One page of the visible Latest contracts the proposal would affect (see the docstring).

    ``next_cursor`` is set while candidates remain, even when this page has no entry. The
    session is closed before the documents are matched.
    """
    visible = scope_clause(
        scope, folder_col=Contract.folder_id, ancestors_col=Contract.ancestor_ids
    )
    if visible is None:
        return ImpactPage([], [], None)
    where = [
        visible,
        Contract.deleted_at.is_(None),
        Contract.latest_version_id.is_not(None),
        Contract.ancestor_ids.contains([term.folder_id]),
    ]
    if cursor is not None:
        where.append(Contract.id > cursor)
    rows = (
        await session.execute(
            select(
                Contract.id,
                Contract.odcs_id,
                Contract.folder_id,
                ContractVersion.id.label("version_id"),
                ContractVersion.semver,
                ContractVersion.name,
            )
            .join(ContractVersion, ContractVersion.id == Contract.latest_version_id)
            .where(*where)
            .order_by(Contract.id)
            .limit(page_size + 1)
        )
    ).all()
    candidates = rows[:page_size]
    next_cursor = encode_cursor(candidates[-1].id) if len(rows) > page_size else None
    version_ids = [row.version_id for row in candidates]
    bound: dict[uuid.UUID, list[ImpactColumn]] = {}
    if version_ids and current is not None and is_breaking(proposal):
        for row in await session.execute(
            select(
                ContractTermBinding.version_id,
                ContractTermBinding.property_pointer,
                ContractTermBinding.column_name,
                ContractTermBinding.term_major,
            )
            .where(
                ContractTermBinding.version_id.in_(version_ids),
                ContractTermBinding.term_id == term.id,
                ContractTermBinding.term_major == current.major,
            )
            .order_by(ContractTermBinding.version_id, ContractTermBinding.id)
        ):
            bound.setdefault(row.version_id, []).append(
                ImpactColumn(
                    pointer=row.property_pointer, column=row.column_name, major=row.term_major
                )
            )
    keys = added_keys(proposal, current)
    documents: dict[uuid.UUID, Any] = {}
    if version_ids and keys:
        documents = {
            row.id: row.document
            for row in await session.execute(
                select(ContractVersion.id, ContractVersion.document).where(
                    ContractVersion.id.in_(version_ids)
                )
            )
        }
    await session.close()
    matches = await asyncio.to_thread(new_matches, documents, keys) if documents else {}

    def entry(row: Any, columns: tuple[ImpactColumn, ...]) -> ImpactContract:
        return ImpactContract(
            contract_id=row.id,
            odcs_id=row.odcs_id,
            folder_id=row.folder_id,
            version_id=row.version_id,
            semver=row.semver,
            name=row.name,
            columns=columns,
        )

    return ImpactPage(
        bound=[
            entry(row, tuple(bound[row.version_id]))
            for row in candidates
            if row.version_id in bound
        ],
        new_matches=[
            entry(row, matches[row.version_id]) for row in candidates if row.version_id in matches
        ],
        next_cursor=next_cursor,
    )


__all__ = [
    "IMPACT_PAGE_SIZE",
    "ImpactColumn",
    "ImpactContract",
    "ImpactPage",
    "added_keys",
    "impact_page",
    "is_breaking",
    "new_matches",
    "version_keys",
]
