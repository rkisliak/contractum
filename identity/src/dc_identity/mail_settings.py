"""Admin-managed outgoing mail in identity: save, reset and the config the mail service pulls.

The ``mail`` section is stored like any platform setting (table ``platform_setting``, ETag
``"mail-r<revision>"``) but only through the routes of ``api/mail_settings.py``: they are the only
code that touches the secrets. A secret is sealed with the mail service's public key before it is
written (``dc_core.secret_box``) and stored only as an envelope in ``platform_secret``, so identity
can never open it. The envelope is bound to the destination it was entered for: a save that changes
the destination (provider, server, port, TLS mode, user name, tenant, client id or mailbox) must
carry a new secret, and a save that changes the destination or sets a secret must carry the acting
admin's own password.

The revision is bumped on every effective write, secrets included, so the one ETag covers the
setup and its secrets for the admin's ``If-Match`` and for the mail service's conditional pull.
Reads here always use a fresh query (never the 5 s settings cache), so a save is seen by the next
pull on any identity replica. Audit events carry the non-secret values and, per secret, only
whether it is set and its generation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from dc_auth.principal import Principal
from dc_core.conditional import require_if_match
from dc_core.mail import MailGraphConfig, MailSecretEnvelope, MailSmtpConfig, MailTransportConfigOut
from dc_core.platform_settings import MailTransportSettings
from dc_core.problems import ProblemError
from dc_core.secret_box import SECRET_SLOTS, SecretBoxError, destination_of, seal
from dc_core.uow import UnitOfWork
from fastapi import Request
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_identity.models import PlatformSecret, PlatformSetting, User
from dc_identity.passwords import PasswordService
from dc_identity.platform_settings import (
    StoredSection,
    lock_settings,
    section_etag,
    write_section,
)
from dc_identity.principal_ids import parse_principal_id
from dc_identity.secret_store import SecretSealer
from dc_identity.security_policy import request_policy
from dc_identity.sessions import root_folder_id
from dc_identity.settings import IdentitySettings
from dc_identity.throttle import LoginThrottler, throttle_keys

SECTION = "mail"
SLOT_OF = {"smtp": "smtp_password", "graph": "graph_client_secret"}


@dataclass(frozen=True)
class MailState:
    """The stored mail setup: ``raw`` as written, ``value`` normalised, the secret rows and the
    revision (0 = never written)."""

    raw: dict[str, Any]
    value: dict[str, Any]
    revision: int
    secrets: dict[str, tuple[dict[str, Any], int]]

    @property
    def etag(self) -> str:
        return section_etag(SECTION, self.revision)


@dataclass(frozen=True)
class MailSaveResult:
    revision: int
    secrets: dict[str, bool]

    @property
    def etag(self) -> str:
        return section_etag(SECTION, self.revision)


def _canonical(raw: dict[str, Any]) -> dict[str, Any]:
    return MailTransportSettings.model_validate(raw).model_dump(mode="json")


def _destination(value: dict[str, Any]) -> tuple[str | int, ...] | None:
    provider = value["provider"]
    return None if provider is None else destination_of(provider, value[provider])


def _invalid(pointer: str, detail: str, *, slug: str = "validation-error") -> ProblemError:
    return ProblemError(
        422,
        slug,
        "Unprocessable Content",
        detail,
        errors=[{"pointer": pointer, "detail": detail}],
    )


async def _secret_rows(session: AsyncSession) -> dict[str, PlatformSecret]:
    rows = (
        (await session.execute(select(PlatformSecret).where(PlatformSecret.section == SECTION)))
        .scalars()
        .all()
    )
    return {row.name: row for row in rows}


async def load_mail(session: AsyncSession) -> MailState:
    """The stored setup and its sealed secrets (revision 0 and nothing set when never written)."""
    row = (
        await session.execute(select(PlatformSetting).where(PlatformSetting.section == SECTION))
    ).scalar_one_or_none()
    raw = dict(row.value) if row is not None else {}
    secrets = {
        name: (dict(item.envelope), item.generation)
        for name, item in (await _secret_rows(session)).items()
    }
    return MailState(raw, _canonical(raw), row.revision if row is not None else 0, secrets)


def _secret_state(secrets: dict[str, tuple[dict[str, Any], int]]) -> dict[str, dict[str, Any]]:
    return {
        slot: {"set": slot in secrets, "generation": secrets[slot][1] if slot in secrets else 0}
        for slot in SECRET_SLOTS
    }


def _event_view(value: dict[str, Any], secrets: dict[str, tuple[dict[str, Any], int]]) -> Any:
    return {SECTION: value, "mail_secrets": _secret_state(secrets)}


async def _verify_own_password(
    request: Request, principal: Principal, password: SecretStr | None
) -> None:
    """MAIL-06: the acting local admin re-enters their own password.

    Always 403 (never 401, which would sign the admin out of the UI). A wrong password counts on
    the login throttle of that account and client address exactly as a sign-in does; a locked key
    answers 429 before any hashing. A caller that is not a local user has no password to re-enter.
    """
    ref = parse_principal_id(principal.id)
    if ref is None or ref.kind != "local_user":
        raise ProblemError(
            403,
            "step-up-unavailable",
            "Forbidden",
            "This account cannot confirm the change with a password.",
        )
    if password is None:
        raise ProblemError(
            403,
            "step-up-required",
            "Forbidden",
            "Confirm this change with your own password.",
        )
    settings: IdentitySettings = request.app.state.settings
    passwords: PasswordService = request.app.state.passwords
    factory = request.app.state.session_factory
    async with factory() as session:
        user = (
            await session.execute(select(User).where(User.id == ref.local_id))
        ).scalar_one_or_none()
    if user is None or not user.is_active or user.password_hash is None:
        raise ProblemError(
            403,
            "step-up-unavailable",
            "Forbidden",
            "This account cannot confirm the change with a password.",
        )
    policy = await request_policy(request)
    throttler = LoginThrottler(factory, settings, policy)
    keys = throttle_keys(user.username, request.client.host if request.client else "unknown")
    await throttler.ensure_not_locked(keys)
    if not await passwords.verify(user.password_hash, password.get_secret_value()):
        await throttler.record_failure(keys)
        raise ProblemError(403, "step-up-invalid", "Forbidden", "The password is not correct.")
    await throttler.reset(keys[0])


async def save_mail(
    uow: UnitOfWork,
    sealer: SecretSealer,
    principal: Principal,
    *,
    values: MailTransportSettings,
    secrets: dict[str, SecretStr | None],
    current_password: SecretStr | None,
    if_match: str | None,
    request: Request,
) -> MailSaveResult:
    """Save the mail setup (and a secret) in one audited transaction.

    A no-change save writes nothing and records nothing. A destination change needs a new secret
    (422 ``mail-secret-required``) and the admin's password; so does setting a secret.
    """
    session = uow.session
    await lock_settings(session)
    state = await load_mail(session)
    require_if_match(if_match, state.etag)

    new_value = values.model_dump(mode="json")
    provider = new_value["provider"]
    active = SLOT_OF.get(provider) if provider else None
    supplied = {slot: item.get_secret_value() for slot, item in secrets.items() if item is not None}
    stray = sorted(set(supplied) - ({active} if active else set()))
    if stray:
        raise _invalid(f"/secrets/{stray[0]}", "A secret can only be set for the chosen provider.")

    destination_changed = _destination(new_value) != _destination(state.value)
    if (
        active is not None
        and active not in supplied
        and (destination_changed or active not in state.secrets)
    ):
        raise _invalid(
            f"/secrets/{active}",
            "Enter the secret again: it is needed for this server or account.",
            slug="mail-secret-required",
        )
    if new_value == state.value and not supplied:
        return MailSaveResult(
            state.revision, {slot: slot in state.secrets for slot in SECRET_SLOTS}
        )

    sealed: dict[str, dict[str, Any]] = {}
    if active is not None and active in supplied:  # stray secrets were refused above
        key = await sealer.public_key()  # 503 before the password is checked or counted
        try:
            sealed[active] = seal(
                key, active, supplied[active], destination_of(provider, new_value[provider])
            )
        except SecretBoxError as exc:
            raise _invalid(
                f"/secrets/{active}",
                str(exc),
                slug="mail-secret-required" if not supplied[active] else "validation-error",
            ) from None
    if destination_changed or supplied:
        await _verify_own_password(request, principal, current_password)

    rows = await _secret_rows(session)
    after_secrets: dict[str, tuple[dict[str, Any], int]] = {}
    for slot in SECRET_SLOTS:
        row = rows.get(slot)
        if slot != active:
            if row is not None:
                await session.delete(row)
        elif slot in sealed:
            generation = state.secrets[slot][1] + 1 if slot in state.secrets else 1
            if row is None:
                session.add(
                    PlatformSecret(
                        section=SECTION, name=slot, envelope=sealed[slot], generation=generation
                    )
                )
            else:
                row.envelope = sealed[slot]
                row.generation = generation
            after_secrets[slot] = (sealed[slot], generation)
        elif row is not None:
            after_secrets[slot] = (dict(row.envelope), row.generation)

    stored = StoredSection(SECTION, state.raw, state.revision, None, None)
    await write_section(session, stored, new_value)
    uow.audit(
        "settings.updated",
        "platform_settings",
        SECTION,
        before=_event_view(state.value, state.secrets),
        after=_event_view(new_value, after_secrets),
        scope_path=[await root_folder_id(session)],
    )
    await uow.commit()
    return MailSaveResult(
        state.revision + 1, {slot: slot in after_secrets for slot in SECRET_SLOTS}
    )


async def reset_mail(uow: UnitOfWork, *, if_match: str | None) -> MailSaveResult:
    """Clear the stored setup and both secrets (no password: it only returns mail to the Helm
    default). Nothing stored means nothing written and no event."""
    session = uow.session
    await lock_settings(session)
    state = await load_mail(session)
    require_if_match(if_match, state.etag)
    if not state.raw and not state.secrets:
        return MailSaveResult(state.revision, {slot: False for slot in SECRET_SLOTS})
    for row in (await _secret_rows(session)).values():
        await session.delete(row)
    stored = StoredSection(SECTION, state.raw, state.revision, None, None)
    await write_section(session, stored, {})
    uow.audit(
        "settings.updated",
        "platform_settings",
        SECTION,
        before=_event_view(state.value, state.secrets),
        after=_event_view(_canonical({}), {}),
        scope_path=[await root_folder_id(session)],
    )
    await uow.commit()
    return MailSaveResult(state.revision + 1, {slot: False for slot in SECRET_SLOTS})


async def mail_config_view(session: AsyncSession) -> MailTransportConfigOut:
    """A fresh read of what the mail service needs: the active provider's destination and its
    sealed secret only."""
    state = await load_mail(session)
    provider = state.value["provider"]
    if provider is None:
        return MailTransportConfigOut(revision=state.revision)
    target = state.value[provider]
    held = state.secrets.get(SLOT_OF[provider])
    envelope = MailSecretEnvelope.model_validate(held[0]) if held is not None else None
    if provider == "smtp":
        return MailTransportConfigOut(
            revision=state.revision,
            provider="smtp",
            smtp=MailSmtpConfig.model_validate(target),
            secret=envelope,
        )
    return MailTransportConfigOut(
        revision=state.revision,
        provider="graph",
        graph=MailGraphConfig.model_validate(
            {key: target[key] for key in ("tenant_id", "client_id", "mailbox")}
        ),
        secret=envelope,
    )
