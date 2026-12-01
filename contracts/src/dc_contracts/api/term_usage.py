"""Bound meaning, read side: Where used and the meanings of a version (IMPC-01, IMPC-05).

Two routers, because the routes live under both public prefixes contracts owns:

* ``glossary_router`` (``/api/v1/glossary``): ``GET /terms/{term_id}/usage``, the contracts that
  bind a term.
* ``contracts_router`` (``/api/v1/contracts``):
  ``GET /contracts/{contract_id}/versions/{ref}/meanings``, every bound column of one version
  with its meaning where the caller may read the term.

No route here counts. A list is a keyset page whose WHERE clause holds the caller's
``contract:read-published`` scope, and a term the caller may not read is the same 404 as an
unknown one, so none of these routes tells a caller about a contract or a term it may not see.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated

from dc_auth.authorizer import Authorizer, FolderScope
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
from dc_contracts.glossary.models import GlossaryTerm
from dc_contracts.glossary.service import not_found
from dc_contracts.glossary.usage import (
    MAX_WHERE_USED_PAGE_SIZE,
    WHERE_USED_PAGE_SIZE,
    UsageContract,
    version_meanings,
    where_used_page,
)
from dc_contracts.glossary.visibility import (
    TermScopes,
    decisive_permission,
    is_term_visible,
    load_term_scopes,
)
from dc_contracts.impact import parse_cursor, scope_for
from dc_contracts.lifecycle import parts_of

glossary_router = PolicyRouter(prefix="/api/v1/glossary", tags=["glossary"])
contracts_router = PolicyRouter(prefix="/api/v1/contracts")

READ_PUBLISHED = "contract:read-published"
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


__all__ = ["contracts_router", "glossary_router"]
