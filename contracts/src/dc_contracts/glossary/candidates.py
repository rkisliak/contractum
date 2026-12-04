"""Glossary candidates: type families, key ownership and the visibility-trimmed reads.

A candidate is a group of observed columns (evidence) in one partition: the Organization folder
of the evidence, or the ROOT folder for evidence directly at ROOT (``contract.organization_id``
already holds exactly that id). ``glossary_candidate_key`` says which candidate owns a
(partition, key, type family); the detector files new evidence under the owner whatever its state,
so a dismissed candidate stays dismissed, a merged one forwards to its target and a promoted one
stays promoted. The detector never merges two existing candidates: stewards do.

Visibility (DETC-04): an evidence row is visible when the caller's ``contract:read-published``
scope covers its folder (contract evidence) or its ``glossary:curate`` scope does (upload
evidence). A candidate is listed only with at least one visible evidence row, and its label,
inferred type and evidence come from visible rows only. Lists are keyset pages without counts; an
unknown and a hidden candidate are the same ``None`` (the route's one 404).
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from dc_auth.authorizer import AuthorizerUnavailable, FolderScope
from dc_core.problems import ProblemError
from fastapi import Request
from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.models import (
    GlossaryCandidate,
    GlossaryCandidateEvidence,
    GlossaryCandidateKey,
    GlossaryDetectPartition,
)
from dc_contracts.glossary.visibility import unavailable
from dc_contracts.search import scope_clause

READ_PUBLISHED = "contract:read-published"
CURATE = "glossary:curate"
DETECTOR_ACTOR = "system:glossary-detector"

TYPE_FAMILIES = (
    "string",
    "integer",
    "number",
    "boolean",
    "date",
    "timestamp",
    "time",
    "object",
    "array",
    "unknown",
)
# ODCS logicalType values that name a family directly.
_LOGICAL_FAMILIES = {
    "string": "string",
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
    "date": "date",
    "timestamp": "timestamp",
    "time": "time",
    "object": "object",
    "array": "array",
}
# Physical type prefixes, checked in order (so "timestamp" wins over "time").
_PHYSICAL_PREFIXES: tuple[tuple[str, str], ...] = (
    ("varchar", "string"),
    ("nvarchar", "string"),
    ("character", "string"),
    ("char", "string"),
    ("nchar", "string"),
    ("text", "string"),
    ("ntext", "string"),
    ("string", "string"),
    ("uuid", "string"),
    ("bigint", "integer"),
    ("smallint", "integer"),
    ("tinyint", "integer"),
    ("integer", "integer"),
    ("int", "integer"),
    ("numeric", "number"),
    ("decimal", "number"),
    ("float", "number"),
    ("double", "number"),
    ("real", "number"),
    ("number", "number"),
    ("money", "number"),
    ("boolean", "boolean"),
    ("bool", "boolean"),
    ("bit", "boolean"),
    ("datetime", "timestamp"),
    ("timestamp", "timestamp"),
    ("date", "date"),
    ("time", "time"),
    ("jsonb", "object"),
    ("json", "object"),
    ("variant", "object"),
    ("object", "object"),
    ("struct", "object"),
    ("map", "object"),
    ("array", "array"),
)

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_DETAIL_EVIDENCE = 50
MAX_SAMPLE_KEYS = 5
MAX_CURSOR_CHARS = 64
MAX_Q_CHARS = 200
_CURSOR = "g:"


def type_family(logical_type: str | None, physical_type: str | None) -> str:
    """The type family of a column: ODCS ``logicalType`` first, else a physical-type prefix."""
    if isinstance(logical_type, str):
        family = _LOGICAL_FAMILIES.get(logical_type.strip().lower())
        if family is not None:
            return family
    if isinstance(physical_type, str):
        physical = physical_type.strip().lower()
        if physical.endswith("[]"):
            return "array"
        for prefix, family in _PHYSICAL_PREFIXES:
            if physical.startswith(prefix):
                return family
    return "unknown"


async def mark_dirty(session: AsyncSession, partition_ids: Sequence[uuid.UUID]) -> None:
    """Flag partitions for the next clustering pass (insert or update, in id order)."""
    ids = sorted(set(partition_ids), key=str)
    if not ids:
        return
    statement = insert(GlossaryDetectPartition).values(
        [{"partition_folder_id": pid, "dirty": True} for pid in ids]
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=["partition_folder_id"],
            set_={"dirty": True, "changed_at": func.now()},
        )
    )


async def _resolve_owner(session: AsyncSession, candidate_id: uuid.UUID) -> uuid.UUID:
    """Follow ``merged_into_id`` to the candidate that stands for a merged one (cycle-safe)."""
    seen: set[uuid.UUID] = set()
    current = candidate_id
    while current not in seen:
        seen.add(current)
        target = await session.scalar(
            select(GlossaryCandidate.merged_into_id).where(GlossaryCandidate.id == current)
        )
        if target is None:
            return current
        current = target
    return current


async def _lock_owner(session: AsyncSession, candidate_id: uuid.UUID) -> uuid.UUID:
    """Lock the owner row and follow a merge that committed after the owner was resolved.

    The lock holds until the keys are filed, so no merge can strand them under a closed row.
    """
    current = candidate_id
    while True:
        target = (
            await session.execute(
                select(GlossaryCandidate.merged_into_id)
                .where(GlossaryCandidate.id == current)
                .with_for_update()
            )
        ).scalar_one()
        if target is None:
            return current
        current = target


async def assign_clusters(
    session: AsyncSession,
    partition_id: uuid.UUID,
    clusters: Sequence[Sequence[tuple[str, str]]],
) -> int:
    """File each cluster of (key, type family) under its owner; returns the candidates created.

    A cluster with an owned key goes to the lowest-id owner (after following merges), whatever
    its state; its other keys join that owner. A cluster with no owned key becomes one open
    candidate. Two existing candidates are never merged here.
    """
    created = 0
    for cluster in clusters:
        members = sorted(set(cluster))
        if not members:
            continue
        owned = (
            await session.scalars(
                select(GlossaryCandidateKey.candidate_id)
                .where(
                    GlossaryCandidateKey.partition_folder_id == partition_id,
                    or_(
                        *(
                            and_(
                                GlossaryCandidateKey.key == key,
                                GlossaryCandidateKey.type_family == family,
                            )
                            for key, family in members
                        )
                    ),
                )
                .distinct()
            )
        ).all()
        if owned:
            owners = {await _resolve_owner(session, cid) for cid in owned}
            owner = await _lock_owner(session, min(owners))
        else:
            owner = (
                await session.execute(
                    insert(GlossaryCandidate)
                    .values(
                        partition_folder_id=partition_id,
                        state="open",
                        created_by=DETECTOR_ACTOR,
                        updated_by=DETECTOR_ACTOR,
                    )
                    .returning(GlossaryCandidate.id)
                )
            ).scalar_one()
            created += 1
        await session.execute(
            insert(GlossaryCandidateKey)
            .values(
                [
                    {
                        "partition_folder_id": partition_id,
                        "key": key,
                        "type_family": family,
                        "candidate_id": owner,
                    }
                    for key, family in members
                ]
            )
            .on_conflict_do_nothing(index_elements=["partition_folder_id", "key", "type_family"])
        )
    return created


# --- reads ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CandidateScopes:
    """The caller's ``contract:read-published`` and ``glossary:curate`` scopes."""

    published: FolderScope
    curate: FolderScope


async def load_candidate_scopes(request: Request) -> CandidateScopes:
    """Ask identity once per request; any doubt is 503, never an unfiltered answer."""
    authorizer = request.app.state.authorizer_factory(request)
    principal = request.state.principal
    try:
        published = await authorizer.accessible_folders(principal, READ_PUBLISHED)
        curate = await authorizer.accessible_folders(principal, CURATE)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    if not isinstance(published, FolderScope) or not isinstance(curate, FolderScope):
        raise unavailable()
    return CandidateScopes(published=published, curate=curate)


def visible_evidence_clause(scopes: CandidateScopes) -> ColumnElement[bool] | None:
    """Evidence rows the caller may see, or ``None`` when it sees none (issue no query)."""
    parts: list[ColumnElement[bool]] = []
    for source, scope in (("contract", scopes.published), ("upload", scopes.curate)):
        clause = scope_clause(
            scope,
            folder_col=GlossaryCandidateEvidence.folder_id,
            ancestors_col=GlossaryCandidateEvidence.folder_ancestor_ids,
        )
        if clause is not None:
            parts.append(and_(GlossaryCandidateEvidence.source == source, clause))
    return or_(*parts) if parts else None


def _evidence_of(candidate_id: Any) -> ColumnElement[bool]:
    """Join condition: evidence rows filed under a candidate through its owned keys."""
    # The list passes ``GlossaryCandidate.id`` from two levels up. Auto-correlation reaches one
    # level only, so without ``correlate_except`` the candidate table joined in here uncorrelated
    # and every candidate matched any visible (or ``q``-matching) evidence row.
    return exists(
        select(1)
        .where(
            GlossaryCandidateKey.candidate_id == candidate_id,
            GlossaryCandidateKey.partition_folder_id
            == GlossaryCandidateEvidence.partition_folder_id,
            GlossaryCandidateKey.key == GlossaryCandidateEvidence.key,
            GlossaryCandidateKey.type_family == GlossaryCandidateEvidence.type_family,
        )
        .correlate_except(GlossaryCandidateKey)
    )


def _invalid_cursor() -> ProblemError:
    return ProblemError(
        422,
        "validation-error",
        "Unprocessable Content",
        "The request failed validation.",
        errors=[{"pointer": "/query/cursor", "detail": "cursor is not valid"}],
    )


def encode_cursor(candidate_id: uuid.UUID) -> str:
    """The list cursor: base64url (no padding) of ``g:<uuid>``."""
    raw = f"{_CURSOR}{candidate_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(raw: str) -> uuid.UUID:
    """Inverse of :func:`encode_cursor`; anything else (another list's cursor too) is a 422."""
    try:
        if len(raw) > MAX_CURSOR_CHARS:
            raise ValueError("cursor too long")
        padded = raw + "=" * (-len(raw) % 4)
        decoded = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True).decode(
            "utf-8", errors="strict"
        )
        if not decoded.startswith(_CURSOR):
            raise ValueError("another list's cursor")
        position = uuid.UUID(decoded.removeprefix(_CURSOR))
        if encode_cursor(position) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, UnicodeError, binascii.Error:
        raise _invalid_cursor() from None
    return position


@dataclass(frozen=True)
class CandidateSummary:
    id: uuid.UUID
    partition_folder_id: uuid.UUID
    state: str
    label: str
    logical_type: str | None
    sample_keys: list[str]


@dataclass(frozen=True)
class CandidatePage:
    items: list[CandidateSummary]
    next_cursor: str | None


@dataclass(frozen=True)
class EvidenceRow:
    source: str
    folder_id: uuid.UUID
    contract_id: uuid.UUID | None
    version_id: uuid.UUID | None
    table_name: str | None
    pointer: str | None
    column_name: str
    logical_type: str | None
    physical_type: str | None
    description: str | None


@dataclass(frozen=True)
class CandidateDetail:
    """A visible candidate: the steward's fixed meaning, links, evidence and ``can_act``.

    ``can_act`` says whether the caller's ``glossary:curate`` scope covers the partition folder
    (the authority of every candidate action); it is a hint, the action routes check again.
    """

    summary: CandidateSummary
    evidence: list[EvidenceRow]
    meaning_name: str | None
    meaning_definition: str | None
    meaning_logical_type: str | None
    merged_into_id: uuid.UUID | None
    term_id: uuid.UUID | None
    can_act: bool


def partition_ancestors(
    partition_id: uuid.UUID, folder_ancestor_ids: Sequence[uuid.UUID]
) -> tuple[uuid.UUID, ...] | None:
    """The partition's own root-first chain, cut from an evidence folder's chain below it."""
    chain = list(folder_ancestor_ids)
    if partition_id not in chain:
        return None
    return tuple(chain[: chain.index(partition_id) + 1])


async def is_candidate_visible(
    session: AsyncSession, scopes: CandidateScopes, candidate_id: uuid.UUID
) -> bool:
    """Whether the caller sees at least one evidence row of the candidate (unknown: False)."""
    visible = visible_evidence_clause(scopes)
    if visible is None:
        return False
    found = await session.scalar(
        select(
            exists(
                select(1)
                .select_from(GlossaryCandidateEvidence)
                .where(visible, _evidence_of(candidate_id))
            )
        )
    )
    return bool(found)


async def _summaries(
    session: AsyncSession,
    visible: ColumnElement[bool],
    rows: Sequence[tuple[uuid.UUID, uuid.UUID, str]],
) -> list[CandidateSummary]:
    """Label, type and sample keys per candidate, computed from visible evidence only."""
    if not rows:
        return []
    ids = [row[0] for row in rows]
    stats = (
        await session.execute(
            select(
                GlossaryCandidateKey.candidate_id,
                func.mode().within_group(GlossaryCandidateEvidence.column_name),
                func.mode().within_group(GlossaryCandidateEvidence.logical_type),
                func.array_agg(func.distinct(GlossaryCandidateEvidence.key)),
            )
            .join(
                GlossaryCandidateEvidence,
                and_(
                    GlossaryCandidateKey.partition_folder_id
                    == GlossaryCandidateEvidence.partition_folder_id,
                    GlossaryCandidateKey.key == GlossaryCandidateEvidence.key,
                    GlossaryCandidateKey.type_family == GlossaryCandidateEvidence.type_family,
                ),
            )
            .where(GlossaryCandidateKey.candidate_id.in_(ids), visible)
            .group_by(GlossaryCandidateKey.candidate_id)
        )
    ).all()
    by_id = {row[0]: row for row in stats}
    out: list[CandidateSummary] = []
    for cid, partition, state in rows:
        stat = by_id.get(cid)
        if stat is None:
            continue
        keys = sorted(str(key) for key in (stat[3] or []))[:MAX_SAMPLE_KEYS]
        out.append(
            CandidateSummary(
                id=cid,
                partition_folder_id=partition,
                state=state,
                label=str(stat[1]),
                logical_type=stat[2],
                sample_keys=keys,
            )
        )
    return out


async def list_candidates(
    session: AsyncSession,
    scopes: CandidateScopes,
    *,
    state: str,
    partition_folder_id: uuid.UUID | None,
    q: str | None,
    limit: int,
    cursor: uuid.UUID | None,
) -> CandidatePage:
    """One keyset page (by id) of candidates with at least one visible evidence row; no count."""
    visible = visible_evidence_clause(scopes)
    if visible is None:
        return CandidatePage(items=[], next_cursor=None)
    evidence_filter: list[ColumnElement[bool]] = [visible, _evidence_of(GlossaryCandidate.id)]
    if q:
        pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        evidence_filter.append(
            or_(
                GlossaryCandidateEvidence.column_name.ilike(pattern, escape="\\"),
                GlossaryCandidateEvidence.key.ilike(pattern, escape="\\"),
            )
        )
    statement = (
        select(GlossaryCandidate.id, GlossaryCandidate.partition_folder_id, GlossaryCandidate.state)
        .where(
            GlossaryCandidate.state == state,
            exists(select(1).select_from(GlossaryCandidateEvidence).where(*evidence_filter)),
        )
        .order_by(GlossaryCandidate.id)
        .limit(limit + 1)
    )
    if partition_folder_id is not None:
        statement = statement.where(GlossaryCandidate.partition_folder_id == partition_folder_id)
    if cursor is not None:
        statement = statement.where(GlossaryCandidate.id > cursor)
    rows = [(row[0], row[1], row[2]) for row in (await session.execute(statement)).all()]
    more = len(rows) > limit
    rows = rows[:limit]
    items = await _summaries(session, visible, rows)
    next_cursor = encode_cursor(rows[-1][0]) if more and rows else None
    return CandidatePage(items=items, next_cursor=next_cursor)


async def get_candidate(
    session: AsyncSession, scopes: CandidateScopes, candidate_id: uuid.UUID
) -> CandidateDetail | None:
    """A candidate with up to 50 visible evidence rows; ``None`` for unknown and hidden alike."""
    visible = visible_evidence_clause(scopes)
    if visible is None:
        return None
    head = await session.get(GlossaryCandidate, candidate_id)
    if head is None:
        return None
    summaries = await _summaries(
        session, visible, [(head.id, head.partition_folder_id, head.state)]
    )
    if not summaries:
        return None
    evidence = (
        await session.scalars(
            select(GlossaryCandidateEvidence)
            .where(visible, _evidence_of(candidate_id))
            .order_by(GlossaryCandidateEvidence.id)
            .limit(MAX_DETAIL_EVIDENCE)
        )
    ).all()
    # A prune may have committed between the summary and this read.
    if not evidence:
        return None
    chain = partition_ancestors(head.partition_folder_id, evidence[0].folder_ancestor_ids)
    return CandidateDetail(
        meaning_name=head.meaning_name,
        meaning_definition=head.meaning_definition,
        meaning_logical_type=head.meaning_logical_type,
        merged_into_id=head.merged_into_id,
        term_id=head.term_id,
        can_act=chain is not None and scopes.curate.covers(head.partition_folder_id, chain),
        summary=summaries[0],
        evidence=[
            EvidenceRow(
                source=row.source,
                folder_id=row.folder_id,
                contract_id=row.contract_id,
                version_id=row.version_id,
                table_name=row.table_name,
                pointer=row.pointer,
                column_name=row.column_name,
                logical_type=row.logical_type,
                physical_type=row.physical_type,
                description=row.description,
            )
            for row in evidence
        ],
    )
