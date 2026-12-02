"""The per-folder mandatory glossary-binding switch (MAND-02, MAND-03).

``GET|PUT|DELETE /api/v1/validation/folders/{folder_id}/glossary-policy``. A Data Steward, Policy
Manager or Global admin (``glossary:mandate``) sets a folder's switch to ``matching`` or
``every``; it applies to the folder and below. A folder may only ask for a level at least as
strong as its ancestors' effective one (409 ``glossary-policy-weaker``), and may weaken or clear
only its own row. Turning a level on stamps its ``enforce_at`` with the governance grace
(``runtime_settings.effective_warn_days``), so a new switch warns before it blocks. Each change is
one audited write; the folder chain always comes from the PDP decision, never from the body.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from dc_auth.deps import UnitOfWorkDep, current_decision, parse_bearer, require
from dc_core.app import read_session
from dc_core.policy import PolicyRouter
from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork
from fastapi import Depends, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, cast, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_validation.glossary import load_policy_rows, policy_row
from dc_validation.glossary_policy import (
    MODE_STRENGTH,
    EffectiveGlossaryPolicy,
    LevelState,
    effective_mode,
    resolve_glossary_policy,
)
from dc_validation.models import GlossaryPolicy
from dc_validation.rulesets import db_now, not_found
from dc_validation.runtime_settings import effective_warn_days
from dc_validation.settings import ValidationSettings

router = PolicyRouter(prefix="/api/v1/validation")

POLICY_SET = "glossary_policy.set"
POLICY_CLEARED = "glossary_policy.cleared"
_LOCK_NAMESPACE = "dc.glossary_policy:"


class GlossaryPolicyIn(BaseModel):
    """The level a folder asks for."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["matching", "every"]


class GlossaryPolicyRowOut(BaseModel):
    """A folder's own stored switch."""

    folder_id: uuid.UUID
    mode: Literal["matching", "every"]
    matching_enforce_at: datetime
    every_enforce_at: datetime | None
    grace_days: int
    revision: int
    updated_at: datetime
    updated_by: str


class GlossaryPolicyLevelOut(BaseModel):
    """One level of the effective switch."""

    active: bool
    enforced: bool
    enforce_at: datetime | None
    grace_days: int
    source_folder_id: uuid.UUID | None


class GlossaryPolicyEffectiveOut(BaseModel):
    """What applies to the folder: its own row and its ancestors' rows together."""

    mode: Literal["matching", "every"] | None
    matching: GlossaryPolicyLevelOut
    every: GlossaryPolicyLevelOut


class GlossaryPolicyOut(BaseModel):
    """A folder's switch: its own row (null when it inherits) and the effective levels."""

    folder_id: uuid.UUID
    own: GlossaryPolicyRowOut | None
    effective: GlossaryPolicyEffectiveOut


async def _path_folder_id(folder_id: uuid.UUID) -> uuid.UUID:
    return folder_id


def _archived() -> ProblemError:
    return ProblemError(
        409, "folder-archived", "Conflict", "The folder is archived; its subtree is read-only."
    )


def _weaker() -> ProblemError:
    return ProblemError(
        409,
        "glossary-policy-weaker",
        "Conflict",
        "A folder above already requires a stronger glossary binding level. A folder may only "
        "make the requirement stricter.",
    )


def _level_out(level: LevelState) -> GlossaryPolicyLevelOut:
    return GlossaryPolicyLevelOut(
        active=level.active,
        enforced=level.enforced,
        enforce_at=level.enforce_at,
        grace_days=level.grace_days,
        source_folder_id=level.source_folder_id,
    )


def _row_out(row: GlossaryPolicy) -> GlossaryPolicyRowOut:
    return GlossaryPolicyRowOut(
        folder_id=row.folder_id,
        mode="every" if row.mode == "every" else "matching",
        matching_enforce_at=row.matching_enforce_at,
        every_enforce_at=row.every_enforce_at,
        grace_days=row.grace_days,
        revision=row.revision,
        updated_at=row.updated_at,
        updated_by=row.updated_by,
    )


def _out(
    folder_id: uuid.UUID, own: GlossaryPolicy | None, effective: EffectiveGlossaryPolicy
) -> GlossaryPolicyOut:
    return GlossaryPolicyOut(
        folder_id=folder_id,
        own=_row_out(own) if own is not None else None,
        effective=GlossaryPolicyEffectiveOut(
            mode=effective_mode(effective),
            matching=_level_out(effective.matching),
            every=_level_out(effective.every),
        ),
    )


def _chain(request: Request) -> tuple[uuid.UUID, tuple[uuid.UUID, ...]]:
    """The path folder and its ancestors (root first, without the folder), from the decision."""
    facts = current_decision(request).folder
    if facts is None:  # pragma: no cover - ALLOW with a target always carries the facts
        raise not_found()
    if facts.archived and request.method != "GET":
        raise _archived()
    ancestors = tuple(folder for folder in facts.ancestor_ids if folder != facts.id)
    return facts.id, ancestors


async def _own_row(
    session: AsyncSession, folder_id: uuid.UUID, *, lock: bool
) -> GlossaryPolicy | None:
    statement = select(GlossaryPolicy).where(GlossaryPolicy.folder_id == folder_id)
    if lock:
        statement = statement.with_for_update()
    return (await session.execute(statement)).scalar_one_or_none()


async def _lock_folder(uow: UnitOfWork, folder_id: uuid.UUID) -> None:
    """One transaction advisory lock per folder, so two writers of one switch take turns."""
    seed = cast(literal(0), BigInteger)
    lock_id = func.hashtextextended(literal(_LOCK_NAMESPACE + str(folder_id)), seed)
    await uow.session.execute(select(func.pg_advisory_xact_lock(lock_id)))


async def _effective(
    session: AsyncSession,
    folder_id: uuid.UUID,
    ancestors: tuple[uuid.UUID, ...],
    own: GlossaryPolicy | None,
    now: datetime,
) -> EffectiveGlossaryPolicy:
    rows = await load_policy_rows(session, ancestors)
    if own is not None:
        rows.append(policy_row(own))
    return resolve_glossary_policy(rows, now)


_RESPONSES: dict[int | str, dict[str, object]] = {
    404: {"description": "Folder not found, or not visible to the caller"},
    503: {"description": "Authorization or the governance settings are temporarily unavailable"},
}


@router.get(
    "/folders/{folder_id}/glossary-policy",
    summary="Get a folder's glossary binding switch",
    response_model=GlossaryPolicyOut,
    dependencies=[require("glossary:read-approved", target=_path_folder_id)],
    responses=_RESPONSES,
)
async def get_glossary_policy(
    request: Request, session: Annotated[AsyncSession, Depends(read_session)]
) -> GlossaryPolicyOut:
    """The folder's own switch and what applies to it from the folder chain."""
    folder_id, ancestors = _chain(request)
    now = await db_now(session)
    own = await _own_row(session, folder_id, lock=False)
    effective = await _effective(session, folder_id, ancestors, own, now)
    # Build the answer before the rollback: it expires the loaded row, and reading an expired
    # attribute afterwards would try a lazy load outside the async context (a 500).
    answer = _out(folder_id, own, effective)
    await session.rollback()
    return answer


@router.put(
    "/folders/{folder_id}/glossary-policy",
    summary="Set a folder's glossary binding switch",
    response_model=GlossaryPolicyOut,
    dependencies=[require("glossary:mandate", target=_path_folder_id)],
    responses={
        **_RESPONSES,
        403: {"description": "The caller can read the folder but may not set its switch"},
        409: {
            "description": "The folder is archived (folder-archived), or a folder above requires "
            "a stronger level (glossary-policy-weaker)"
        },
        422: {"description": "The body is invalid"},
    },
)
async def set_glossary_policy(
    body: GlossaryPolicyIn, request: Request, uow: UnitOfWorkDep
) -> GlossaryPolicyOut:
    """Turn the switch on or change its level; repeating the current level is a no-op.

    Turning a level on stamps its ``enforce_at`` with now plus the governance grace. Strengthening
    ``matching`` to ``every`` keeps ``matching_enforce_at``; weakening keeps it too and clears
    ``every_enforce_at``.
    """
    folder_id, ancestors = _chain(request)
    settings: ValidationSettings = request.app.state.settings
    warn_days = await effective_warn_days(
        request.app.state.settings_client, parse_bearer(request), settings
    )
    session = uow.session
    await _lock_folder(uow, folder_id)
    now = await db_now(session)
    inherited = resolve_glossary_policy(await load_policy_rows(session, ancestors), now)
    strongest = effective_mode(inherited)
    if strongest is not None and MODE_STRENGTH[body.mode] < MODE_STRENGTH[strongest]:
        raise _weaker()
    own = await _own_row(session, folder_id, lock=True)
    if own is not None and own.mode == body.mode:
        effective = await _effective(session, folder_id, ancestors, own, now)
        return _out(folder_id, own, effective)
    enforce_at = now + timedelta(days=warn_days)
    before = UnitOfWork.snapshot(own) if own is not None else None
    if own is None:
        own = GlossaryPolicy(
            folder_id=folder_id,
            mode=body.mode,
            matching_enforce_at=enforce_at,
            every_enforce_at=enforce_at if body.mode == "every" else None,
            grace_days=warn_days,
            revision=1,
        )
        session.add(own)
    else:
        own.mode = body.mode
        own.every_enforce_at = enforce_at if body.mode == "every" else None
        own.grace_days = warn_days
        own.revision = own.revision + 1
    await session.flush()
    await session.refresh(own)
    uow.audit(
        POLICY_SET,
        "glossary_policy",
        folder_id,
        before=before,
        after=UnitOfWork.snapshot(own),
        scope_path=(*ancestors, folder_id),
        aggregate_version=own.revision,
    )
    effective = await _effective(session, folder_id, ancestors, own, now)
    out = _out(folder_id, own, effective)
    await uow.commit()
    return out


@router.delete(
    "/folders/{folder_id}/glossary-policy",
    summary="Clear a folder's glossary binding switch",
    status_code=204,
    dependencies=[require("glossary:mandate", target=_path_folder_id)],
    responses={
        **_RESPONSES,
        403: {"description": "The caller can read the folder but may not clear its switch"},
        409: {"description": "The folder is archived (folder-archived)"},
    },
)
async def clear_glossary_policy(request: Request, uow: UnitOfWorkDep) -> Response:
    """Remove the folder's own switch; switches of folders above still apply. Idempotent."""
    folder_id, ancestors = _chain(request)
    await _lock_folder(uow, folder_id)
    own = await _own_row(uow.session, folder_id, lock=True)
    if own is not None:
        before = UnitOfWork.snapshot(own)
        await uow.session.delete(own)
        await uow.session.flush()
        uow.audit(
            POLICY_CLEARED,
            "glossary_policy",
            folder_id,
            before=before,
            after=None,
            scope_path=(*ancestors, folder_id),
            aggregate_version=before["revision"],
        )
        await uow.commit()
    return Response(status_code=204)
