"""Glossary candidate routes: the auto-detected candidate terms (DETC-01, DETC-04).

Both reads are principal-level ``glossary:list`` and trimmed by the caller's scopes in SQL
(``glossary.candidates``): a candidate shows only with at least one evidence row in a folder where
the caller may read published contracts (contract evidence) or curate the glossary (upload
evidence). Label, type and evidence come from those rows only. No count or total anywhere; an
unknown and a hidden candidate are the same 404.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from typing import Annotated, Literal

from dc_auth.deps import require
from dc_core.app import read_session
from dc_core.policy import PolicyRouter
from fastapi import Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary import candidates
from dc_contracts.glossary.service import not_found
from dc_contracts.search import reject_nul

router = PolicyRouter(prefix="/api/v1/glossary", tags=["glossary"])

CandidateState = Literal["open", "dismissed", "promoted", "merged"]


class GlossaryCandidateItemOut(BaseModel):
    """One candidate as the caller sees it: label and type from visible evidence only."""

    id: uuid.UUID
    partition_folder_id: uuid.UUID
    state: CandidateState
    label: str
    logical_type: str | None
    sample_keys: list[str]


class GlossaryCandidateListOut(BaseModel):
    """One keyset page of candidates. There is no count or total."""

    items: list[GlossaryCandidateItemOut]
    next_cursor: str | None


class GlossaryCandidateEvidenceOut(BaseModel):
    """One observed column: where it was seen, its names and types, never a data value."""

    source: Literal["contract", "upload"]
    folder_id: uuid.UUID
    contract_id: uuid.UUID | None
    version_id: uuid.UUID | None
    table_name: str | None
    pointer: str | None
    column_name: str
    logical_type: str | None
    physical_type: str | None
    description: str | None


class GlossaryCandidateOut(GlossaryCandidateItemOut):
    """A candidate with at most 50 of the evidence rows the caller may see."""

    evidence: list[GlossaryCandidateEvidenceOut]


def _item(summary: candidates.CandidateSummary) -> GlossaryCandidateItemOut:
    return GlossaryCandidateItemOut.model_validate(asdict(summary))


@router.get(
    "/candidates",
    summary="List glossary candidates",
    response_model=GlossaryCandidateListOut,
    dependencies=[require("glossary:list")],
    responses={
        422: {"description": "Invalid state, limit, query or cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def list_glossary_candidates(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    state: CandidateState = "open",
    partition_folder_id: uuid.UUID | None = None,
    q: Annotated[str | None, Query(min_length=1, max_length=candidates.MAX_Q_CHARS)] = None,
    limit: Annotated[int, Query(ge=1, le=candidates.MAX_LIMIT)] = candidates.DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=candidates.MAX_CURSOR_CHARS)] = None,
) -> GlossaryCandidateListOut:
    """Candidates with at least one column you may see, oldest first. ``q`` matches a visible
    column name or its normalised key."""
    reject_nul(q=q)
    position = candidates.decode_cursor(cursor) if cursor is not None else None
    scopes = await candidates.load_candidate_scopes(request)
    page = await candidates.list_candidates(
        session,
        scopes,
        state=state,
        partition_folder_id=partition_folder_id,
        q=q,
        limit=limit,
        cursor=position,
    )
    return GlossaryCandidateListOut(
        items=[_item(summary) for summary in page.items], next_cursor=page.next_cursor
    )


@router.get(
    "/candidates/{candidate_id}",
    summary="Get a glossary candidate",
    response_model=GlossaryCandidateOut,
    dependencies=[require("glossary:list")],
    responses={
        404: {"description": "Candidate not found, or not visible to the caller"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def get_glossary_candidate(
    candidate_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
) -> GlossaryCandidateOut:
    """A candidate with the columns you may see; unknown and hidden candidates answer 404."""
    scopes = await candidates.load_candidate_scopes(request)
    detail = await candidates.get_candidate(session, scopes, candidate_id)
    if detail is None:
        raise not_found()
    return GlossaryCandidateOut.model_validate(
        {
            **asdict(detail.summary),
            "evidence": [asdict(row) for row in detail.evidence],
        }
    )
