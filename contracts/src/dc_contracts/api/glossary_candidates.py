"""Glossary candidate routes: detected candidate terms, candidate sources and decisions.

Reads (DETC-01, DETC-04): both are principal-level ``glossary:list`` and trimmed by the caller's
scopes in SQL (``glossary.candidates``): a candidate shows only with at least one evidence row in
a folder where the caller may read published contracts (contract evidence) or curate the glossary
(upload evidence). Label, type and evidence come from those rows only. No count or total
anywhere; an unknown and a hidden candidate are the same 404. The detail's ``can_act`` says
whether the caller curates the candidate's partition folder.

Candidate sources (DETC-02): ``POST /folders/{folder_id}/candidate-sources`` (``glossary:curate``
at the folder, dry run by default) reads a column inventory (``glossary.uploads``) and, for real,
stores names and types only and wakes the detector after the commit.

Decisions (DETC-03): fix the meaning, merge, dismiss and promote need ``glossary:curate`` at the
candidate's partition folder (``candidate_partition``: an unknown or hidden candidate is the same
404 before the policy runs, so a 403 only ever answers a caller who sees the candidate).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import asdict
from typing import Annotated, Literal

from dc_auth.authz_wire import PrincipalRef
from dc_auth.deps import UnitOfWorkDep, authenticate, current_decision, require
from dc_auth.principal import Principal
from dc_core.app import read_session
from dc_core.body import read_body_capped
from dc_core.policy import PolicyRouter
from dc_core.problems import ProblemError
from fastapi import Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.api.glossary import GlossaryTermProposalIn, _archived, _content, _Scopes
from dc_contracts.glossary import candidate_actions, candidates
from dc_contracts.glossary.fields import GlossaryLogicalType, Meaning, TermName
from dc_contracts.glossary.models import GlossaryCandidate
from dc_contracts.glossary.service import (
    check_owner,
    check_related_terms,
    not_found,
    refuse_visible_name_conflict,
)
from dc_contracts.glossary.upload_io import MEDIA_TYPES, media_type_of
from dc_contracts.glossary.uploads import (
    UploadCaps,
    apply_candidate_source,
    parse_candidate_source,
)
from dc_contracts.search import reject_nul
from dc_contracts.settings import ContractsSettings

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


class GlossaryCandidateMeaningOut(BaseModel):
    """The meaning a steward fixed on the candidate (each part may still be empty)."""

    name: str | None
    definition: str | None
    logical_type: str | None


class GlossaryCandidateOut(GlossaryCandidateItemOut):
    """A candidate with at most 50 of the evidence rows the caller may see.

    ``can_act`` is true when the caller may curate the candidate's partition folder, which every
    decision needs (a hint for the UI; the decision routes check again). ``merged_into_id`` and
    ``term_id`` point at the merge target and the promoted term."""

    evidence: list[GlossaryCandidateEvidenceOut]
    meaning: GlossaryCandidateMeaningOut | None
    merged_into_id: uuid.UUID | None
    term_id: uuid.UUID | None
    can_act: bool


class GlossaryCandidateSourceRowErrorOut(BaseModel):
    """One problem of one row of an uploaded file: a fixed text, never the submitted value."""

    row: int
    field: str | None
    problem: str


class GlossaryCandidateSourceOut(BaseModel):
    """The check (dry run) or the result of a candidate source upload.

    ``rows`` counts the file's columns, ``ready`` those without a problem; ``added`` and
    ``upload_id`` are set only when the upload was stored."""

    dry_run: bool
    rows: int
    ready: int
    added: int
    upload_id: uuid.UUID | None
    errors: list[GlossaryCandidateSourceRowErrorOut]


class GlossaryCandidateMeaningIn(BaseModel):
    """The meaning to fix on a candidate. Send only the parts to change; null clears one."""

    model_config = ConfigDict(extra="forbid")

    name: TermName | None = None
    definition: Meaning | None = None
    logical_type: GlossaryLogicalType | None = None


class GlossaryCandidateMergeIn(BaseModel):
    """The open candidate of the same Organization that takes this one's columns."""

    model_config = ConfigDict(extra="forbid")

    into_candidate_id: uuid.UUID


DismissReason = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=candidate_actions.DISMISS_REASON_MAX_CHARS,
    ),
]


class GlossaryCandidateDismissIn(BaseModel):
    """Why the candidate is not a term (1 to 500 characters); kept with the candidate only."""

    model_config = ConfigDict(extra="forbid")

    reason: DismissReason


class GlossaryCandidatePromoteIn(GlossaryTermProposalIn):
    """A new term proposed from the candidate: the propose route's fields and limits, plus the
    folder, which must be the candidate's partition folder or a folder below it."""

    folder_id: uuid.UUID


class GlossaryCandidatePromoteOut(BaseModel):
    """The promoted candidate and the Proposed term it became (it awaits approval)."""

    candidate_id: uuid.UUID
    term_id: uuid.UUID
    version_id: uuid.UUID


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
    return _detail_out(detail)


def _detail_out(detail: candidates.CandidateDetail) -> GlossaryCandidateOut:
    meaning = (detail.meaning_name, detail.meaning_definition, detail.meaning_logical_type)
    # The fixed meaning and the links are curators' working notes: a term not yet approved
    # must not show to someone who only reads a column's contract.
    if not detail.can_act:
        meaning = (None, None, None)
    return GlossaryCandidateOut.model_validate(
        {
            **asdict(detail.summary),
            "evidence": [asdict(row) for row in detail.evidence],
            "meaning": (
                None
                if meaning == (None, None, None)
                else {"name": meaning[0], "definition": meaning[1], "logical_type": meaning[2]}
            ),
            "merged_into_id": detail.merged_into_id if detail.can_act else None,
            "term_id": detail.term_id if detail.can_act else None,
            "can_act": detail.can_act,
        }
    )


# --- candidate sources -------------------------------------------------------------------------


async def _path_folder_id(folder_id: uuid.UUID) -> uuid.UUID:
    return folder_id


_SOURCE_FILE = {"schema": {"type": "string", "format": "binary"}}
_SOURCE_BODY = {
    "requestBody": {
        "required": True,
        "content": {media_type: _SOURCE_FILE for media_type in MEDIA_TYPES},
    }
}


@router.post(
    "/folders/{folder_id}/candidate-sources",
    summary="Upload a column inventory as a glossary candidate source",
    status_code=201,
    response_model=GlossaryCandidateSourceOut,
    dependencies=[require("glossary:curate", target=_path_folder_id)],
    openapi_extra=_SOURCE_BODY,
    responses={
        200: {
            "description": "Dry run: every row checked, nothing stored",
            "model": GlossaryCandidateSourceOut,
        },
        403: {"description": "The caller can read the folder but may not curate its glossary"},
        404: {"description": "Folder not found, or not visible to the caller"},
        409: {"description": "Folder is archived"},
        413: {
            "description": "The file is above the byte cap, or holds more columns or tables "
            "than the caps"
        },
        415: {"description": "Content-Type is not text/csv or application/json"},
        422: {
            "description": "The file cannot be read (import-unreadable), or the real upload "
            "found row errors and stored nothing (import-invalid)"
        },
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def upload_glossary_candidate_source(
    folder_id: uuid.UUID,
    request: Request,
    response: Response,
    uow: UnitOfWorkDep,
    dry_run: Annotated[
        bool,
        Query(
            description="true (the default) checks the file and stores nothing; false stores "
            "the columns, only when the check finds no errors"
        ),
    ] = True,
) -> GlossaryCandidateSourceOut:
    """Check a contractum-catalog file, a JSON array or a CSV file of columns, or store it as a
    candidate source of this folder. Only table, column and type are kept; a newer upload
    replaces the older columns of the same tables. All or nothing."""
    facts = current_decision(request).folder
    if facts is None:
        raise not_found()
    if facts.archived:
        raise _archived()
    media_type = media_type_of(request.headers.get("content-type"))
    settings: ContractsSettings = request.app.state.settings
    limit = settings.glossary_candidate_upload_max_bytes
    raw = await read_body_capped(request, limit, detail=f"The file exceeds the {limit}-byte limit.")
    caps = UploadCaps(max_rows=settings.glossary_candidate_upload_max_rows)
    # CPU-bound (csv, JSON and cell checks): off the event loop.
    parsed = await asyncio.to_thread(parse_candidate_source, raw, media_type, caps)
    errors = [
        GlossaryCandidateSourceRowErrorOut(row=e.row, field=e.field, problem=e.problem)
        for e in parsed.errors
    ]
    if dry_run:
        response.status_code = 200
        return GlossaryCandidateSourceOut(
            dry_run=True,
            rows=parsed.row_count,
            ready=parsed.ready,
            added=0,
            upload_id=None,
            errors=errors,
        )
    if errors:
        raise ProblemError(
            422,
            "import-invalid",
            "Unprocessable Content",
            "The file has errors, so nothing was stored. Fix the rows and check the file again.",
            row_errors=[e.model_dump() for e in errors],
        )
    result = await apply_candidate_source(uow, facts, parsed, actor_id=uow.actor.id)
    # Commit before answering and before waking the detector: the rows must be durable.
    await uow.commit()
    request.app.state.candidate_detector.wake()
    return GlossaryCandidateSourceOut(
        dry_run=False,
        rows=parsed.row_count,
        ready=parsed.ready,
        added=result.added,
        upload_id=result.upload_id,
        errors=[],
    )


# --- decisions ----------------------------------------------------------------------------------


async def candidate_partition(
    candidate_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    _principal: Annotated[Principal, Depends(authenticate)],
) -> uuid.UUID:
    """Route target resolver: the candidate's partition folder.

    An unknown candidate and one the caller does not see are the same 404, answered here before
    the policy asks for ``glossary:curate``, so the policy's 403 never confirms a hidden id. The
    scopes are kept on ``request.state`` for the handler.
    """
    partition = await session.scalar(
        select(GlossaryCandidate.partition_folder_id).where(GlossaryCandidate.id == candidate_id)
    )
    if partition is None:
        raise not_found()
    scopes = await candidates.load_candidate_scopes(request)
    if not await candidates.is_candidate_visible(session, scopes, candidate_id):
        raise not_found()
    request.state.candidate_scopes = scopes
    return partition


def _partition_facts(request: Request) -> tuple[candidates.CandidateScopes, tuple[uuid.UUID, ...]]:
    """The scopes the resolver read and the partition folder's chain (the events' scope)."""
    facts = current_decision(request).folder
    if facts is None:
        raise not_found()
    if facts.archived:
        raise _archived()
    scopes: candidates.CandidateScopes = request.state.candidate_scopes
    return scopes, facts.ancestor_ids


async def _answer(
    session: AsyncSession, scopes: candidates.CandidateScopes, candidate_id: uuid.UUID
) -> GlossaryCandidateOut:
    detail = await candidates.get_candidate(session, scopes, candidate_id)
    if detail is None:
        raise not_found()
    return _detail_out(detail)


_ACTION_RESPONSES: dict[int | str, dict[str, object]] = {
    403: {"description": "The caller sees the candidate but may not curate its Organization"},
    404: {"description": "Candidate not found, or not visible to the caller"},
    409: {
        "description": "The candidate was dismissed, merged or promoted already, or the "
        "Organization folder is archived"
    },
    503: {"description": "Authorization is temporarily unavailable"},
}


@router.patch(
    "/candidates/{candidate_id}",
    summary="Fix the meaning of a glossary candidate",
    response_model=GlossaryCandidateOut,
    dependencies=[require("glossary:curate", target=candidate_partition)],
    responses={**_ACTION_RESPONSES, 422: {"description": "A field is invalid"}},
)
async def update_glossary_candidate(
    candidate_id: uuid.UUID,
    body: GlossaryCandidateMeaningIn,
    request: Request,
    uow: UnitOfWorkDep,
) -> GlossaryCandidateOut:
    """Store the name, definition and logical type a steward fixed on an open candidate; they
    prefill a promotion."""
    scopes, scope_path = _partition_facts(request)
    changes = {field: getattr(body, field) for field in body.model_fields_set}
    await candidate_actions.update_meaning(uow, candidate_id, changes, scope_path=scope_path)
    await uow.commit()
    return await _answer(uow.session, scopes, candidate_id)


@router.post(
    "/candidates/{candidate_id}/merge",
    summary="Merge a glossary candidate into another",
    response_model=GlossaryCandidateOut,
    dependencies=[require("glossary:curate", target=candidate_partition)],
    responses={
        **_ACTION_RESPONSES,
        422: {
            "description": "The target is this candidate, not open, of another Organization or "
            "not visible (candidate-merge-refused)"
        },
    },
)
async def merge_glossary_candidate(
    candidate_id: uuid.UUID,
    body: GlossaryCandidateMergeIn,
    request: Request,
    uow: UnitOfWorkDep,
) -> GlossaryCandidateOut:
    """Move this open candidate's columns to another open candidate of the same Organization;
    this one becomes merged. Answers the target."""
    scopes, scope_path = _partition_facts(request)
    target = body.into_candidate_id
    if target == candidate_id or not await candidates.is_candidate_visible(
        uow.session, scopes, target
    ):
        raise candidate_actions.merge_refused()
    await candidate_actions.merge_candidates(uow, candidate_id, target, scope_path=scope_path)
    await uow.commit()
    return await _answer(uow.session, scopes, target)


@router.post(
    "/candidates/{candidate_id}/dismiss",
    summary="Dismiss a glossary candidate",
    response_model=GlossaryCandidateOut,
    dependencies=[require("glossary:curate", target=candidate_partition)],
    responses={**_ACTION_RESPONSES, 422: {"description": "The reason is missing or too long"}},
)
async def dismiss_glossary_candidate(
    candidate_id: uuid.UUID,
    body: GlossaryCandidateDismissIn,
    request: Request,
    uow: UnitOfWorkDep,
) -> GlossaryCandidateOut:
    """Dismiss an open candidate for good, with a reason; later detection keeps it dismissed."""
    scopes, scope_path = _partition_facts(request)
    await candidate_actions.dismiss_candidate(uow, candidate_id, body.reason, scope_path=scope_path)
    await uow.commit()
    return await _answer(uow.session, scopes, candidate_id)


@router.post(
    "/candidates/{candidate_id}/promote",
    summary="Promote a glossary candidate to a proposed term",
    status_code=201,
    response_model=GlossaryCandidatePromoteOut,
    dependencies=[require("glossary:curate", target=candidate_partition)],
    responses={
        403: {
            "description": "The caller sees the candidate but may not curate its Organization "
            "or the target folder"
        },
        404: {"description": "Candidate not found, or not visible to the caller"},
        409: {
            "description": "The candidate is not open, the folder is archived, or an approved "
            "term you can see in the folder chain already uses the name or a synonym"
        },
        422: {
            "description": "A field is invalid, the owner is not a known user or group, or the "
            "folder is outside the candidate's Organization (candidate-target-refused)"
        },
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def promote_glossary_candidate(
    candidate_id: uuid.UUID,
    body: GlossaryCandidatePromoteIn,
    request: Request,
    response: Response,
    uow: UnitOfWorkDep,
) -> GlossaryCandidatePromoteOut:
    """Propose a new term from an open candidate in its Organization folder or a folder below.
    The term is proposed, never approved: a Data Steward or Global admin decides it in the
    review queue."""
    decision_facts = current_decision(request).folder
    if decision_facts is None:
        raise not_found()
    principal = request.state.principal
    authorizer = request.app.state.authorizer_factory(request)
    facts = await candidate_actions.check_promote_target(
        authorizer, principal, decision_facts.id, body.folder_id
    )
    owner = PrincipalRef(type=body.owner.type, id=body.owner.id)
    await check_owner(authorizer, principal, owner)
    content = _content(body, owner)
    scopes = _Scopes(request)
    await check_related_terms(uow.session, body.related_term_ids, term_id=None, load_scopes=scopes)
    await refuse_visible_name_conflict(
        uow.session,
        folder_id=facts.id,
        ancestor_ids=facts.ancestor_ids,
        content=content,
        exclude_term_id=None,
        load_scopes=scopes,
    )
    promotion = await candidate_actions.promote_candidate(
        uow, candidate_id, facts, content, scope_path=decision_facts.ancestor_ids
    )
    await uow.commit()
    response.headers["Location"] = f"/api/v1/glossary/terms/{promotion.term.id}"
    return GlossaryCandidatePromoteOut(
        candidate_id=candidate_id, term_id=promotion.term.id, version_id=promotion.version.id
    )
