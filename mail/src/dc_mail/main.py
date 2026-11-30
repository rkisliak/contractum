"""Mail app factory (``uvicorn --factory dc_mail.main:create_mail_app``).

One internal route, no database, no outbox, no queue. Callers are authenticated by ``dc_auth`` and
authorized by the identity PDP (``mail:send``) like every other ``/internal`` route (D-105).

The From name and address are the Global admin's stored sender (platform settings, section
``notifications``), resolved here with the request's own bearer and never taken from the caller;
without a readable stored value ``DC_SMTP_FROM`` is used (quick 261120-0yd, D-26).

Where the transport comes from is decided per send (``effective.py``): Mailpit evaluation and Helm
management use ``DC_SMTP_*`` and never ask identity; otherwise identity is asked on every send (a
conditional GET with the caller's own bearer). A stored setup is used whole, its secret opened with
the mail private key; nothing stored means ``DC_SMTP_*``. When identity cannot answer within the
stale bound, or refuses, the send is refused with 503 ``mail-config-unavailable``; it never falls
back to ``DC_SMTP_*``. After a rejected credential the setup is fetched once more and the send is
retried once if a new setup was saved in the meantime. The outcome of every send is reported to
identity in the background.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
import structlog
from asgi_correlation_id import correlation_id
from dc_auth.about import about_router
from dc_auth.authorizer import AuthorizerFactory
from dc_auth.deps import auth_lifespan, authenticate, parse_bearer, require
from dc_auth.issuers import AuthSettings
from dc_auth.principal import Principal
from dc_auth.remote import remote_authorizer_factory
from dc_core.app import LifespanHook, create_app
from dc_core.mail import MAX_MAIL_BODY_BYTES, MailOutcome, MailSendIn, MailSendOut
from dc_core.platform_settings import RuntimeSettingsClient, Sender
from dc_core.policy import PolicyRouter
from dc_core.problems import ProblemError
from fastapi import Depends, FastAPI, Request
from pydantic import ValidationError

from dc_mail.config_client import ConfigUnavailable, FetchedConfig, MailConfigClient
from dc_mail.effective import resolve_effective
from dc_mail.keyring import PrivateKeyRing
from dc_mail.settings import MailSettings
from dc_mail.status_client import StatusReporter
from dc_mail.transport import DeliveryFailed, MailMessage, build_transports, deliver

_log = structlog.get_logger("dc_mail")

router = PolicyRouter(prefix="/internal/v1/mail")


def _invalid(errors: list[dict[str, str]]) -> ProblemError:
    return ProblemError(
        422,
        "validation-error",
        "Unprocessable Content",
        "The request failed validation.",
        errors=errors,
    )


def _validation_problem(exc: ValidationError) -> ProblemError:
    """The platform 422: locations and validator messages only, never the submitted values."""
    errors: list[dict[str, str]] = []
    for err in exc.errors(include_input=False, include_context=False, include_url=False):
        if err["type"] == "extra_forbidden":
            pointer = ""  # the key name is caller input
        else:
            pointer = "/" + "/".join(
                str(p).replace("~", "~0").replace("/", "~1") for p in err["loc"]
            )
        errors.append({"pointer": pointer, "detail": str(err["msg"])})
    return _invalid(errors)


async def resolve_sender(request: Request, settings: MailSettings) -> tuple[str | None, str]:
    """The From name (or None) and address, from the platform settings store (D-26).

    The service reads ``notifications.sender`` itself with the request's own bearer (the notifier
    key or a Global admin's token); a caller cannot choose it. Unreadable or invalid means the last
    good value (kept by the client), else ``DC_SMTP_FROM``. Never logs the address.
    """
    client: RuntimeSettingsClient = request.app.state.settings_client
    raw = await client.get("notifications", bearer=parse_bearer(request))
    sender = Sender()
    if raw is not None and isinstance(raw.get("sender"), dict):
        try:
            sender = Sender.model_validate(raw["sender"])
        except ValidationError:
            sender = Sender()
    return sender.name or None, sender.address or settings.smtp_from


def settings_client_hook(auth_settings: AuthSettings, settings: MailSettings) -> LifespanHook:
    """Lifespan hook: ``app.state.settings_client`` reads identity over the shared HTTP client."""

    @asynccontextmanager
    async def _hook(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings_client = RuntimeSettingsClient(
            auth_settings.identity_internal_url,
            ttl_s=settings.settings_ttl_s,
            client=app.state.http,
        )
        yield

    return _hook


def mail_config_hook(auth_settings: AuthSettings, settings: MailSettings) -> LifespanHook:
    """Lifespan hook: ``app.state.config_client``, ``keyring``, ``transports`` and the running
    ``status_reporter``."""

    @asynccontextmanager
    async def _hook(app: FastAPI) -> AsyncIterator[None]:
        app.state.config_client = MailConfigClient(
            auth_settings.identity_internal_url,
            app.state.http,
            max_stale_s=settings.mail_config_max_stale_s,
        )
        app.state.keyring = PrivateKeyRing(settings.mail_secret_key_dir)
        app.state.transports = build_transports(settings, app.state.http)
        reporter = StatusReporter(auth_settings.identity_internal_url, app.state.http)
        app.state.status_reporter = reporter
        reporter.start()
        try:
            yield
        finally:
            await reporter.stop()

    return _hook


def mail_about_defaults(settings: MailSettings) -> Callable[[FastAPI], dict[str, Any]]:
    """The ``setting_defaults`` of mail's About, computed on every request.

    Identity reads ``mail`` to learn the mode, the allow-lists, the key ids the service can open
    secrets with (looked up fresh on every About, so a key just added shows up) and the
    ``DC_SMTP_*`` view. Key ids are public fingerprints; the password is only reported as set or
    not set.
    """

    def _defaults(app: FastAPI) -> dict[str, Any]:
        password = settings.smtp_password
        return {
            "notifications": {"sender": {"name": None, "address": settings.smtp_from}},
            "mail": {
                "mode": settings.mail_mode,
                "allowed_hosts": settings.mail_allowed_hosts,
                "allowed_ports": settings.mail_allowed_ports,
                "key_ids": sorted(app.state.keyring.refresh()),
                "smtp": {
                    "host": settings.smtp_host,
                    "port": settings.smtp_port,
                    "tls": settings.smtp_tls,
                    "username": settings.smtp_username,
                    "password_set": password is not None and bool(password.get_secret_value()),
                },
            },
        }

    return _defaults


def _log_failed(principal: Principal, recipient_count: int, outcome: str) -> None:
    """One warning with counts and an outcome code, never an address, host or secret."""
    _log.warning(
        "mail_send_failed",
        request_id=correlation_id.get(),
        principal_id=principal.id,
        recipient_count=recipient_count,
        accepted=0,
        refused=0,
        outcome=outcome,
    )


def _delivery_failed(code: str) -> ProblemError:
    """The one 503 for a failed delivery: a closed ``code`` and no server text."""
    return ProblemError(
        503, "mail-delivery-failed", "Service Unavailable", "Mail delivery failed.", code=code
    )


# A rejected credential right after a rotation: the setup is fetched once more, and the send is
# repeated once if a different one was saved in the meantime. Both happen before any message data
# is sent, so the retry cannot send a message twice.
_ROTATION_CODES = frozenset({"credentials-rejected", "graph-token-refused"})


def _status_outcome(result: MailSendOut) -> MailOutcome:
    """The outcome code reported to identity for a send that reached the server."""
    if result.accepted > 0:
        return "accepted"
    return "recipient-deferred" if result.deferred == result.refused else "recipient-refused"


async def _deliver_once(
    request: Request, fetched: FetchedConfig | None, message: MailMessage
) -> MailSendOut:
    effective = resolve_effective(
        request.app.state.settings,
        fetched.config if fetched else None,
        request.app.state.keyring,
        etag=fetched.etag if fetched else None,
    )
    return await deliver(effective, message, request.app.state.transports)


async def _deliver_with_rotation(
    request: Request, bearer: str, fetched: FetchedConfig | None, message: MailMessage
) -> MailSendOut:
    """Deliver; on a rejected credential retry once if the saved setup changed since the fetch."""
    try:
        return await _deliver_once(request, fetched, message)
    except DeliveryFailed as exc:
        if fetched is None or exc.code not in _ROTATION_CODES:
            raise
        try:
            fresh = await request.app.state.config_client.fetch(bearer, force=True)
        except ConfigUnavailable:
            raise exc from None
        if fresh.etag is None or fresh.etag == fetched.etag:
            raise
    return await _deliver_once(request, fresh, message)


async def _read_body_capped(request: Request, max_bytes: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > max_bytes:
        raise _invalid([{"pointer": "", "detail": "The request body is too large."}])
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise _invalid([{"pointer": "", "detail": "The request body is too large."}])
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/send",
    summary="Send an email (internal)",
    dependencies=[require("mail:send")],
    response_model=MailSendOut,
    responses={
        401: {"description": "No valid credential"},
        403: {"description": "The caller does not hold mail:send"},
        404: {"description": "Not found"},
        422: {"description": "The request failed validation"},
        503: {
            "description": (
                "Mail was not delivered (mail-delivery-failed, with a closed code), the stored "
                "mail setup cannot be read, or authorization is unavailable"
            )
        },
    },
)
async def send_mail(
    request: Request, principal: Annotated[Principal, Depends(authenticate)]
) -> MailSendOut:
    # The body is read only after the policy dependency ran: an unauthorized caller never makes
    # the service buffer or parse anything.
    settings: MailSettings = request.app.state.settings
    raw = await _read_body_capped(request, MAX_MAIL_BODY_BYTES)
    try:
        payload = MailSendIn.model_validate_json(raw)
    except ValidationError as exc:
        raise _validation_problem(exc) from None
    recipient_count = len(payload.to)
    bearer = parse_bearer(request)
    reporter: StatusReporter = request.app.state.status_reporter
    fetched: FetchedConfig | None = None
    if settings.mail_mode == "open":
        try:
            fetched = await request.app.state.config_client.fetch(bearer)
        except ConfigUnavailable:
            _log_failed(principal, recipient_count, "config-unavailable")
            reporter.report(bearer, "config-unavailable")
            raise ProblemError(
                503,
                "mail-config-unavailable",
                "Service Unavailable",
                "The mail setup cannot be read right now.",
            ) from None
    from_name, from_address = await resolve_sender(request, settings)
    message = MailMessage(
        to=payload.to,
        subject=payload.subject,
        text=payload.text,
        from_name=from_name,
        from_address=from_address,
    )
    try:
        result = await _deliver_with_rotation(request, bearer, fetched, message)
    except DeliveryFailed as exc:
        _log_failed(principal, recipient_count, exc.code)
        reporter.report(bearer, exc.code)
        raise _delivery_failed(exc.code) from None
    reporter.report(bearer, _status_outcome(result))
    outcome = "sent" if result.refused == 0 else "refused" if result.accepted == 0 else "partial"
    _log.info(
        "mail_sent",
        request_id=correlation_id.get(),
        principal_id=principal.id,
        recipient_count=recipient_count,
        accepted=result.accepted,
        refused=result.refused,
        deferred=result.deferred,
        outcome=outcome,
    )
    return result


def create_mail_app(
    settings: MailSettings | None = None,
    auth_settings: AuthSettings | None = None,
    *,
    http_client: httpx.AsyncClient | None = None,
    authorizer_factory: AuthorizerFactory | None = None,
) -> FastAPI:
    """``authorizer_factory`` defaults to identity's PDP; tests pass a stub."""
    settings = settings or MailSettings()
    auth_settings = auth_settings or AuthSettings()
    return create_app(
        service="mail",
        settings=settings,
        routers=[],
        internal_routers=[
            router,
            about_router("mail", setting_defaults=mail_about_defaults(settings)),
        ],
        lifespan_hooks=[
            auth_lifespan(
                auth_settings,
                authorizer_factory=authorizer_factory or remote_authorizer_factory(auth_settings),
                http_client=http_client,
            ),
            settings_client_hook(auth_settings, settings),
            mail_config_hook(auth_settings, settings),
        ],
    )
