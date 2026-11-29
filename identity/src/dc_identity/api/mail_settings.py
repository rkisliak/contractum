"""Outgoing mail setup routes: save and reset for a Global admin, the pull for the mail service.

``PUT /api/v1/identity/settings/mail`` saves the provider, its destination and (optionally) a
secret in one transaction and answers the mail section like ``GET /settings`` does (values,
write-only state, ``ETag``). It is refused with 409 while Helm manages mail and with 503 when the
mail service cannot be asked. The secret is sealed with the mail service's public key before it is
stored, so identity can never open it again, and it is bound to the destination it was entered
for. A save that changes the destination or sets a secret must be confirmed (403
``step-up-required``, ``step-up-invalid`` or ``step-up-unavailable``, never 401, so the UI keeps its
session): a local admin sends their own password, an Entra admin the grant of a fresh Microsoft
sign-in. ``POST /step-up/start`` hands an Entra admin the single-use nonce for that sign-in and
``POST /step-up`` turns the resulting ID token into the single-use grant (``stepup.py``).
``DELETE`` clears the setup and both secrets with no confirmation: it only returns mail to the Helm
default.

``GET /internal/v1/settings/mail`` is what the mail service pulls: the active provider's
destination and its sealed secret, with the ETag ``"mail-r<revision>"`` (304 for a match). It reads
the database directly, so a save is seen by the next pull on any identity replica. No response of
this module ever carries a plaintext secret.

This router is listed before the generic settings router so ``/settings/{section}`` never shadows
``/settings/mail``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from dc_auth.deps import UnitOfWorkDep, authenticate, parse_bearer, require
from dc_auth.principal import Principal
from dc_core.app import read_session
from dc_core.conditional import parse_etag_list
from dc_core.mail import MailStatusIn, MailTransportConfigOut
from dc_core.platform_settings import MailTransportSettings
from dc_core.policy import PolicyRouter
from dc_core.problems import ProblemError
from fastapi import Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from dc_identity import mail_settings as mail
from dc_identity.api.settings import IdentitySettingsSectionOut, section_out, service_defaults
from dc_identity.mail_state import mail_facts
from dc_identity.mail_test import (
    IdentityMailTestIn,
    IdentityMailTestOut,
    MailTestLimiter,
    SendStatusThrottle,
    record_send_status,
    resolve_recipient,
    run_mail_test,
)
from dc_identity.platform_settings import SettingsStore, section_etag
from dc_identity.secret_store import SecretSealer
from dc_identity.settings import IdentitySettings
from dc_identity.stepup import start_step_up, verify_id_token_step_up

router = PolicyRouter(prefix="/api/v1/identity/settings/mail")
internal_router = PolicyRouter(prefix="/internal/v1/settings/mail")

_ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "No valid token"},
    403: {
        "description": (
            "Only a Global admin may change settings; or the save needs the admin's own "
            "password or Microsoft re-authentication grant (step-up-required, step-up-invalid, "
            "step-up-unavailable)"
        )
    },
}


class IdentityMailSecretsIn(BaseModel):
    """The write-only secrets of a save. A field left out keeps the stored secret."""

    model_config = ConfigDict(extra="forbid")

    smtp_password: SecretStr | None = Field(default=None, max_length=1024)
    graph_client_secret: SecretStr | None = Field(default=None, max_length=1024)


class IdentityMailSettingsIn(BaseModel):
    """A mail save: the section values, the secrets and the admin's own password."""

    model_config = ConfigDict(extra="forbid")

    values: MailTransportSettings
    secrets: IdentityMailSecretsIn = Field(default_factory=IdentityMailSecretsIn)
    current_password: SecretStr | None = Field(default=None, max_length=1024)
    step_up_grant: SecretStr | None = Field(
        default=None,
        max_length=256,
        description="The grant of a fresh Microsoft sign-in (Entra admins). Single use.",
    )


class IdentityMailStepUpStartOut(BaseModel):
    """The nonce an Entra admin sends to Microsoft with the sign-in request."""

    nonce: str
    expires_at: datetime


class IdentityMailStepUpIn(BaseModel):
    """The ID token that Microsoft returned for the sign-in that carried the nonce."""

    model_config = ConfigDict(extra="forbid")

    id_token: SecretStr = Field(max_length=8192)


class IdentityMailStepUpOut(BaseModel):
    """The single-use grant that confirms one mail save."""

    grant: str
    expires_at: datetime


def _store(request: Request) -> SettingsStore:
    found: SettingsStore = request.app.state.platform_settings
    return found


def _sealer(request: Request) -> SecretSealer:
    sealer: SecretSealer = request.app.state.secret_sealer
    return sealer


@router.put(
    "",
    response_model=IdentitySettingsSectionOut,
    dependencies=[require("settings:write")],
    summary="Save the outgoing mail setup",
    responses={
        **_ADMIN_ONLY,
        409: {"description": "Helm manages mail (settings-managed-by-helm)"},
        412: {"description": "If-Match does not match the mail setup's current ETag"},
        422: {
            "description": (
                "A value is invalid, or a secret is missing for this server or account "
                "(mail-secret-required); the error carries a JSON pointer"
            )
        },
        428: {"description": "The request carries no If-Match header"},
        429: {"description": "Too many wrong passwords for this account or address"},
        503: {
            "description": (
                "The mail service cannot be asked (service-unavailable) or secrets cannot be "
                "stored right now (secret-store-unavailable)"
            )
        },
    },
)
async def put_mail(
    body: IdentityMailSettingsIn,
    request: Request,
    response: Response,
    uow: UnitOfWorkDep,
    principal: Annotated[Principal, Depends(authenticate)],
    if_match: Annotated[
        str | None,
        Header(description="The mail setup's current ETag (required)."),
    ] = None,
) -> IdentitySettingsSectionOut:
    found = await service_defaults(request)
    stored = await mail.save_mail(
        uow,
        _store(request),
        _sealer(request),
        principal,
        facts=mail_facts(found),
        values=body.values,
        secrets={
            "smtp_password": body.secrets.smtp_password,
            "graph_client_secret": body.secrets.graph_client_secret,
        },
        current_password=body.current_password,
        step_up_grant=body.step_up_grant,
        if_match=if_match,
        request=request,
    )
    response.headers["ETag"] = stored.etag
    return await section_out(request, stored, found)


@router.delete(
    "",
    response_model=IdentitySettingsSectionOut,
    dependencies=[require("settings:write")],
    summary="Clear the outgoing mail setup and its secrets",
    responses={
        **_ADMIN_ONLY,
        412: {"description": "If-Match does not match the mail setup's current ETag"},
        428: {"description": "The request carries no If-Match header"},
    },
)
async def delete_mail(
    request: Request,
    response: Response,
    uow: UnitOfWorkDep,
    if_match: Annotated[
        str | None,
        Header(description="The mail setup's current ETag (required)."),
    ] = None,
) -> IdentitySettingsSectionOut:
    stored = await mail.reset_mail(uow, _store(request), if_match=if_match)
    response.headers["ETag"] = stored.etag
    return await section_out(request, stored)


@router.post(
    "/test",
    response_model=IdentityMailTestOut,
    dependencies=[require("settings:write")],
    summary="Send a test email to your own address",
    responses={
        **_ADMIN_ONLY,
        409: {
            "description": (
                "Your account has no usable address: none in your profile (mail-test-no-address) "
                "or a sign-in name that is not an email address (mail-test-address-unusable)"
            )
        },
        429: {"description": "At most 5 test emails per 10 minutes per admin (Retry-After)"},
    },
)
async def post_mail_test(
    request: Request,
    uow: UnitOfWorkDep,
    principal: Annotated[Principal, Depends(authenticate)],
    body: IdentityMailTestIn | None = None,
) -> IdentityMailTestOut:
    """The body is empty on purpose: a recipient can never be named in the request."""
    async with request.app.state.session_factory() as session:
        recipient = await resolve_recipient(session, principal)
    limiter: MailTestLimiter = request.app.state.mail_test_limiter
    wait = limiter.check(principal.id)
    if wait is not None:
        raise ProblemError(
            429,
            "too-many-attempts",
            "Too Many Requests",
            "Too many test emails; try again later.",
            headers={"Retry-After": str(wait)},
            retry_after_s=wait,
        )
    return await run_mail_test(
        uow, request.app.state.settings, principal, parse_bearer(request), recipient
    )


_STEP_UP_ERRORS: dict[int | str, dict[str, Any]] = {
    **_ADMIN_ONLY,
    403: {
        "description": (
            "Only a Global admin may change settings; or this account cannot re-authenticate "
            "with Microsoft (step-up-unavailable), or the confirmation is not valid "
            "(step-up-invalid)"
        )
    },
}


@router.post(
    "/step-up/start",
    response_model=IdentityMailStepUpStartOut,
    dependencies=[require("settings:write")],
    summary="Start a Microsoft re-authentication for a mail change",
    responses=_STEP_UP_ERRORS,
)
async def post_step_up_start(
    request: Request,
    principal: Annotated[Principal, Depends(authenticate)],
) -> IdentityMailStepUpStartOut:
    """For an Entra admin only: a single-use nonce (5 minutes) for the sign-in with prompt=login."""
    async with request.app.state.session_factory() as session:
        nonce, expires_at = await start_step_up(session, principal)
        await session.commit()
    return IdentityMailStepUpStartOut(nonce=nonce, expires_at=expires_at)


@router.post(
    "/step-up",
    response_model=IdentityMailStepUpOut,
    dependencies=[require("settings:write")],
    summary="Turn a fresh Microsoft sign-in into a single-use grant for a mail change",
    responses={
        **_STEP_UP_ERRORS,
        503: {"description": "Microsoft's signing keys cannot be fetched right now"},
    },
)
async def post_step_up(
    body: IdentityMailStepUpIn,
    request: Request,
    principal: Annotated[Principal, Depends(authenticate)],
) -> IdentityMailStepUpOut:
    """The ID token must be signed by the Entra issuer, carry the nonce from the start call, the
    caller's own object id and an ``auth_time`` no older than 5 minutes. The grant is valid 10
    minutes and works once."""
    settings: IdentitySettings = request.app.state.settings
    grant, expires_at = await verify_id_token_step_up(
        request.app.state.session_factory,
        principal,
        body.id_token.get_secret_value(),
        request.app.state.verifier,
        settings,
    )
    return IdentityMailStepUpOut(grant=grant, expires_at=expires_at)


def _matches(header: str | None, etag: str) -> bool:
    """``If-None-Match`` (weak comparison): ``*`` or any listed tag equal to ``etag``."""
    if header is None:
        return False
    parsed = parse_etag_list(header)
    if parsed is None:
        return False
    if parsed == "*":
        return True
    current = etag.strip('"')
    return any(opaque == current for _weak, opaque in parsed)


@internal_router.get(
    "",
    response_model=MailTransportConfigOut,
    dependencies=[require("mail:send")],
    summary="The effective mail setup for the mail service (internal)",
    responses={
        304: {"description": "The setup has not changed since the ETag in If-None-Match"},
        403: {"description": "The caller may not send mail"},
    },
)
async def get_mail_config(
    response: Response,
    session: Annotated[AsyncSession, Depends(read_session)],
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response | MailTransportConfigOut:
    config = await mail.mail_config_view(session)
    etag = section_etag(mail.SECTION, config.revision)
    if _matches(if_none_match, etag):
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    return config


@internal_router.post(
    "/status",
    status_code=204,
    dependencies=[require("mail:report-status")],
    summary="Report the last mail send result (internal)",
    responses={
        204: {"description": "The result was recorded, or ignored as a repeat of the last one"},
        403: {"description": "The caller may not report mail status"},
    },
)
async def post_mail_status(body: MailStatusIn, request: Request, uow: UnitOfWorkDep) -> Response:
    throttle: SendStatusThrottle = request.app.state.mail_send_status_throttle
    if throttle.allow(body.outcome):
        await record_send_status(uow, body.outcome)
    return Response(status_code=204)


__all__ = ["internal_router", "router"]
