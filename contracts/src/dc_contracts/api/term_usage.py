"""Bound meaning, read side: Where used, impact, updates and meanings (IMPC-01, -02, -04, -05).

Two routers, because the routes live under both public prefixes contracts owns:

* ``glossary_router`` (``/api/v1/glossary``): ``GET /terms/{term_id}/usage``, the contracts that
  bind a term, and ``GET /proposals/{version_id}/impact``, the contracts a pending proposal
  would affect.
* ``contracts_router`` (``/api/v1/contracts``):
  ``GET /contracts/{contract_id}/versions/{ref}/meanings``, every bound column of one version
  with its meaning where the caller may read the term;
  ``GET /contracts/{contract_id}/glossary-updates`` and ``GET /glossary-updates``, the bound
  terms that moved on, for the contract's editors and for their Home page (owners pull these;
  nothing is pushed to them).

No route here counts. A list is a keyset page whose WHERE clause holds the caller's
``contract:read-published`` scope, and a term the caller may not read is the same 404 as an
unknown one, so none of these routes tells a caller about a contract or a term it may not see.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated

from dc_auth.authorizer import Authorizer, AuthorizerUnavailable, FolderScope, Outcome
from dc_auth.deps import recorded_refusal, require
from dc_core.app import read_session
from dc_core.policy import PolicyRouter
from fastapi import Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.access_events import record_content_read
from dc_contracts.api.contracts import contract_folder
from dc_contracts.api.versions import visible_version
from dc_contracts.glossary import queue
from dc_contracts.glossary.impact_preview import ImpactContract, impact_page
from dc_contracts.glossary.models import GlossaryTerm
from dc_contracts.glossary.service import load_version, not_found, proposal_decided
from dc_contracts.glossary.usage import (
    MAX_WHERE_USED_PAGE_SIZE,
    WHERE_USED_PAGE_SIZE,
    ContractUpdates,
    GlossaryUpdate,
    UsageContract,
    glossary_updates_for_contract,
    glossary_updates_page,
    version_meanings,
    where_used_page,
)
from dc_contracts.glossary.visibility import (
    READ,
    TermScopes,
    decisive_permission,
    is_term_visible,
    load_term_scopes,
    unavailable,
)
from dc_contracts.impact import parse_cursor, scope_for
from dc_contracts.lifecycle import parts_of

glossary_router = PolicyRouter(prefix="/api/v1/glossary", tags=["glossary"])
contracts_router = PolicyRouter(prefix="/api/v1/contracts")

READ_PUBLISHED = "contract:read-published"
UPDATE = "contract:update"
MEANINGS_MEDIA_TYPE = "application/json"


# -- DTOs ------------------------------------------------------------------------------------------


class GlossaryBoundColumnOut(BaseModel):
    """One bound column: the property pointer, the binding entry, the pinned major and the
    version the binding resolved to when the version was published (null when it resolved to
    nothing)."""

    pointer: str
    binding_pointer: str
    column: str | None
    major: int
    resolved_version: str | None


class GlossaryUsageVersionOut(BaseModel):
    version_id: uuid.UUID
    semver: str
    columns: list[GlossaryBoundColumnOut]


class GlossaryUsageOlderVersionOut(BaseModel):
    version_id: uuid.UUID
    semver: str
    majors: list[int]


class GlossaryTermUsageItemOut(BaseModel):
    """A contract that binds the term: its newest binding version, at most 20 older ones and
    whether there are more."""

    contract_id: uuid.UUID
    odcs_id: str
    folder_id: uuid.UUID
    name: str | None
    newest: GlossaryUsageVersionOut
    older: list[GlossaryUsageOlderVersionOut]
    more_versions: bool


class GlossaryTermUsagePageOut(BaseModel):
    """One page of the contracts you may read that bind the term. There is no total."""

    items: list[GlossaryTermUsageItemOut]
    next_cursor: str | None


class GlossaryImpactColumnOut(BaseModel):
    """A column the proposal would affect: bound to the current major (``major``), or unbound
    and newly matching one of the proposal's added name or synonym keys (``key``)."""

    pointer: str
    column: str | None
    major: int | None
    key: str | None


class GlossaryImpactContractOut(BaseModel):
    contract_id: uuid.UUID
    odcs_id: str
    folder_id: uuid.UUID
    version_id: uuid.UUID
    semver: str | None
    name: str | None
    columns: list[GlossaryImpactColumnOut]


class GlossaryImpactPageOut(BaseModel):
    """One page of the Latest contracts you may read that the proposal would affect: ``bound``
    for a breaking proposal, ``new_matches`` for added names or synonyms. ``next_cursor`` is set
    while contracts remain to be checked, even when this page found none. There is no total."""

    bound: list[GlossaryImpactContractOut]
    new_matches: list[GlossaryImpactContractOut]
    next_cursor: str | None


class ContractGlossaryUpdateOut(BaseModel):
    """A bound term that moved on: ``deprecated``, or ``superseded`` when its current major is
    above the pinned one. ``name`` is null for a term you may not read."""

    term_id: uuid.UUID
    name: str | None
    pinned_major: int
    current_major: int | None
    state: str


class ContractGlossaryUpdatesOut(BaseModel):
    """The moved-on terms bound by the contract's Latest version, else its newest published
    one; empty when nothing moved on."""

    contract_id: uuid.UUID
    updates: list[ContractGlossaryUpdateOut]


class ContractsGlossaryUpdatesItemOut(BaseModel):
    contract_id: uuid.UUID
    odcs_id: str
    folder_id: uuid.UUID
    version_id: uuid.UUID
    semver: str | None
    name: str | None
    updates: list[ContractGlossaryUpdateOut]


class ContractsGlossaryUpdatesPageOut(BaseModel):
    """One page of the contracts you may edit with at least one moved-on term. No total."""

    items: list[ContractsGlossaryUpdatesItemOut]
    next_cursor: str | None


class ContractMeaningOut(BaseModel):
    """One binding of the version. ``recorded`` is true when ``version`` is the term version
    the binding resolved to at publish, false when it was resolved now. ``state`` is the term's
    state for the pinned major today. ``name``, ``meaning``, ``logical_type`` and
    ``classification`` are set only when you may read the term (``available``)."""

    pointer: str
    binding_pointer: str
    column: str | None
    term_id: str
    major: int
    version: str | None
    recorded: bool
    state: str
    available: bool
    name: str | None
    meaning: str | None
    logical_type: str | None
    classification: str | None


class ContractVersionMeaningsOut(BaseModel):
    contract_id: uuid.UUID
    version_id: uuid.UUID
    semver: str
    bindings: list[ContractMeaningOut]


# -- helpers ---------------------------------------------------------------------------------------


async def visible_term(request: Request, session: AsyncSession, term_id: uuid.UUID) -> GlossaryTerm:
    """The term if the caller may see it; an unknown and a hidden term are the same 404.

    A hidden term is answered only after identity recorded the refusal.
    """
    term = (
        await session.execute(select(GlossaryTerm).where(GlossaryTerm.id == term_id))
    ).scalar_one_or_none()
    if term is None:
        raise not_found()
    scopes = await load_term_scopes(request)
    if not is_term_visible(term, scopes):
        raise await recorded_refusal(request, decisive_permission(term), term.folder_id)
    return term


async def scope_of(request: Request, permission: str) -> FolderScope:
    """The caller's compact scope for ``permission``; an identity outage is 503."""
    authorizer: Authorizer = request.app.state.authorizer_factory(request)
    return await scope_for(authorizer, request.state.principal, permission)


def term_scopes(request: Request) -> Callable[[], Awaitable[TermScopes]]:
    """A loader of the caller's term scopes, awaited only when a bound term is found."""

    async def load() -> TermScopes:
        return await load_term_scopes(request)

    return load


def _usage_item(item: UsageContract) -> GlossaryTermUsageItemOut:
    return GlossaryTermUsageItemOut(
        contract_id=item.contract_id,
        odcs_id=item.odcs_id,
        folder_id=item.folder_id,
        name=item.name,
        newest=GlossaryUsageVersionOut(
            version_id=item.newest.version_id,
            semver=item.newest.semver,
            columns=[GlossaryBoundColumnOut(**column.__dict__) for column in item.newest.columns],
        ),
        older=[
            GlossaryUsageOlderVersionOut(
                version_id=older.version_id, semver=older.semver, majors=list(older.majors)
            )
            for older in item.older
        ],
        more_versions=item.more_versions,
    )


def _impact_out(item: ImpactContract) -> GlossaryImpactContractOut:
    return GlossaryImpactContractOut(
        contract_id=item.contract_id,
        odcs_id=item.odcs_id,
        folder_id=item.folder_id,
        version_id=item.version_id,
        semver=item.semver,
        name=item.name,
        columns=[GlossaryImpactColumnOut(**column.__dict__) for column in item.columns],
    )


def _update_out(update: GlossaryUpdate) -> ContractGlossaryUpdateOut:
    return ContractGlossaryUpdateOut(**update.__dict__)


def _updates_item(item: ContractUpdates) -> ContractsGlossaryUpdatesItemOut:
    return ContractsGlossaryUpdatesItemOut(
        contract_id=item.contract_id,
        odcs_id=item.odcs_id,
        folder_id=item.folder_id,
        version_id=item.version_id,
        semver=item.semver,
        name=item.name,
        updates=[_update_out(update) for update in item.updates],
    )


# -- routes ----------------------------------------------------------------------------------------


@glossary_router.get(
    "/terms/{term_id}/usage",
    summary="List the published contracts that bind a glossary term",
    response_model=GlossaryTermUsagePageOut,
    dependencies=[require("glossary:list")],
    responses={
        404: {"description": "Term not found, or not visible to the caller"},
        422: {"description": "Invalid limit or cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def list_glossary_term_usage(
    term_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    cursor: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_WHERE_USED_PAGE_SIZE)] = WHERE_USED_PAGE_SIZE,
) -> GlossaryTermUsagePageOut:
    """Where a term you may see is used: the contracts you may read whose published versions
    bind it, page by page, with the bound columns of each contract's newest binding version.
    There is no total and no count."""
    after = parse_cursor(cursor, "/query/cursor")
    await visible_term(request, session, term_id)
    scope = await scope_of(request, READ_PUBLISHED)
    page = await where_used_page(session, term_id, scope, after, limit)
    return GlossaryTermUsagePageOut(
        items=[_usage_item(item) for item in page.items], next_cursor=page.next_cursor
    )


@glossary_router.get(
    "/proposals/{version_id}/impact",
    summary="Preview which contracts a glossary proposal would affect",
    response_model=GlossaryImpactPageOut,
    dependencies=[require("glossary:list")],
    responses={
        404: {"description": "Proposal not found, or the caller may not read proposals there"},
        409: {"description": "The proposal was already decided or withdrawn"},
        422: {"description": "Invalid cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def get_glossary_proposal_impact(
    version_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    cursor: Annotated[str | None, Query(max_length=64)] = None,
) -> GlossaryImpactPageOut:
    """Before you decide a pending proposal, page through the Latest contracts you may read in
    the term's folder and below that it would affect: for a breaking change the columns bound
    to the current major, for added names or synonyms the unbound columns that would newly
    match. You need to be allowed to read proposals in the term's folder. Nothing you may not
    see is counted or mentioned."""
    after = parse_cursor(cursor, "/query/cursor")
    term, proposal, _base = await queue.proposal_detail(session, version_id)
    authorizer = request.app.state.authorizer_factory(request)
    try:
        # Identity records a refusal itself; an unreadable proposal is the unknown one's 404.
        decision = await authorizer.check(request.state.principal, READ, term.folder_id)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    if decision.outcome is not Outcome.ALLOW:
        raise not_found()
    if proposal.state != "proposed":
        raise proposal_decided()
    current = await load_version(session, term.current_version_id)
    scope = await scope_of(request, READ_PUBLISHED)
    page = await impact_page(session, term, proposal, current, scope, after)
    return GlossaryImpactPageOut(
        bound=[_impact_out(item) for item in page.bound],
        new_matches=[_impact_out(item) for item in page.new_matches],
        next_cursor=page.next_cursor,
    )


@contracts_router.get(
    "/contracts/{contract_id}/versions/{ref}/meanings",
    summary="Get the meaning of every bound column of a published contract version",
    response_model=ContractVersionMeaningsOut,
    dependencies=[require(READ_PUBLISHED, target=contract_folder)],
    responses={
        404: {
            "description": (
                "Contract not found or not visible, no such published version, or `ref` is "
                "neither `latest` nor a strict SemVer string"
            )
        },
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def get_contract_version_meanings(
    contract_id: uuid.UUID,
    ref: str,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
) -> ContractVersionMeaningsOut:
    """Every glossary binding of one published version (``latest`` or SemVer): the column, the
    term, the pinned major, the term version it resolved to at publish and the term's state,
    with the name, meaning, logical type and classification of each term you may read."""
    contract, version = await visible_version(request, session, contract_id, ref)
    meanings = await version_meanings(session, contract, version, term_scopes(request))
    record_content_read(
        request,
        contract_id=contract_id,
        ref="latest" if ref == "latest" else parts_of(version).text,
        media_type=MEANINGS_MEDIA_TYPE,
        version_id=version.id,
        semver=version.semver,
    )
    return ContractVersionMeaningsOut(
        contract_id=contract_id,
        version_id=version.id,
        semver=version.semver or "",
        bindings=[ContractMeaningOut(**meaning.__dict__) for meaning in meanings],
    )


@contracts_router.get(
    "/contracts/{contract_id}/glossary-updates",
    summary="List the bound glossary terms of a contract that moved on",
    response_model=ContractGlossaryUpdatesOut,
    dependencies=[require(UPDATE, target=contract_folder)],
    responses={
        404: {"description": "Contract not found, or not visible to the caller"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def get_contract_glossary_updates(
    contract_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
) -> ContractGlossaryUpdatesOut:
    """For an editor or admin of the contract: the terms its Latest version (else its newest
    published version) binds that were deprecated or moved to a newer major."""
    updates = await glossary_updates_for_contract(session, contract_id, term_scopes(request))
    return ContractGlossaryUpdatesOut(
        contract_id=contract_id, updates=[_update_out(update) for update in updates]
    )


@contracts_router.get(
    "/glossary-updates",
    summary="List the contracts you may edit whose bound glossary terms moved on",
    response_model=ContractsGlossaryUpdatesPageOut,
    dependencies=[require("contract:list")],
    responses={
        422: {"description": "Invalid cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def list_glossary_updates(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    cursor: Annotated[str | None, Query(max_length=64)] = None,
) -> ContractsGlossaryUpdatesPageOut:
    """For Home: the contracts in folders where you may edit contracts that bind a deprecated
    term or a term with a newer major, page by page. You see an empty page when you may edit
    nothing. There is no total."""
    after = parse_cursor(cursor, "/query/cursor")
    scope = await scope_of(request, UPDATE)
    page = await glossary_updates_page(session, scope, after, term_scopes(request))
    return ContractsGlossaryUpdatesPageOut(
        items=[_updates_item(item) for item in page.items], next_cursor=page.next_cursor
    )


__all__ = ["contracts_router", "glossary_router"]
