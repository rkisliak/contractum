"""The write-only state of the outgoing mail setup, as the Mail tab shows it (phase 17).

``mail_state`` combines what identity stores (the ``mail`` section, the sealed secret rows, the last
test and send result) with what the mail service reports about itself (``MailServiceFacts``, from
the ``mail`` entry of its About ``setting_defaults``). It answers which setup is in force and why
(Helm, admin or default), whether Mailpit evaluation overrides it, which server mail goes to, and,
per secret, only ``set``, ``not-set`` or ``unreadable``.

Nothing secret is ever put into the state: no value, ciphertext, hash, fragment or key id. The
mail service's key ids are used only to decide whether a stored envelope can still be opened.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from dc_core.platform_settings import MailTransportSettings
from dc_core.secret_box import SECRET_SLOTS
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_identity.models import MailStatus, PlatformSecret
from dc_identity.platform_settings import StoredSection

SECTION = "mail"
MAIL_SERVICE = "mail"

Level = Literal["none", "warning", "danger", "expired"]
SecretState = Literal["set", "not-set", "unreadable"]

WARNING_DAYS = 30
DANGER_DAYS = 7


class FactsSmtp(BaseModel):
    """The SMTP setup of the mail service's own configuration. The password is only a flag."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    host: str | None = None
    port: int
    tls: Literal["none", "starttls", "implicit"]
    username: str | None = None
    password_set: bool


class MailServiceFacts(BaseModel):
    """What the mail service reports about itself (``setting_defaults["mail"]`` of its About)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: Literal["mailpit", "helm", "open"]
    allowed_hosts: tuple[str, ...] | None = None
    allowed_ports: tuple[int, ...] = ()
    key_ids: frozenset[str] = frozenset()
    smtp: FactsSmtp


def mail_facts(found: Mapping[str, Mapping[str, Any]]) -> MailServiceFacts | None:
    """The mail service's facts from ``{service: setting_defaults}``; ``None`` when the mail
    service did not answer, sent no ``mail`` entry or sent one that is not well-formed."""
    raw = found.get(MAIL_SERVICE, {}).get(SECTION)
    if not isinstance(raw, dict):
        return None
    try:
        return MailServiceFacts.model_validate(raw)
    except ValidationError:
        return None


def expiry_level(days_left: int) -> Level:
    """The warning level of a client secret that expires in ``days_left`` days.

    More than 30 days: none. 30 down to 8: warning. 7 down to 1: danger. Today or past: expired.
    """
    if days_left <= 0:
        return "expired"
    if days_left <= DANGER_DAYS:
        return "danger"
    if days_left <= WARNING_DAYS:
        return "warning"
    return "none"


@dataclass(frozen=True)
class ActiveServer:
    """Where mail goes now: host, port and encryption for SMTP, the sender mailbox for Graph."""

    kind: Literal["smtp", "graph"]
    host: str | None = None
    port: int | None = None
    tls: str | None = None
    mailbox: str | None = None


@dataclass(frozen=True)
class HelmSmtp:
    """The Helm-managed SMTP setup, view only. The password is a flag, never a value."""

    host: str | None
    port: int
    tls: str
    username: str | None
    password_set: bool


@dataclass(frozen=True)
class MailResult:
    """The last test or send result: a code from the closed vocabulary and its time."""

    outcome: str
    at: datetime | None


@dataclass(frozen=True)
class SecretExpiry:
    """The recorded client-secret expiry date, ``days_left`` counted from today's UTC date."""

    expires_on: date
    days_left: int
    level: Level


@dataclass(frozen=True)
class MailStateView:
    source: Literal["helm", "admin", "default"]
    active_method: Literal["smtp", "graph", "mailpit"]
    managed_by_helm: bool
    mailpit_evaluation: bool
    mail_service_reachable: bool
    active_server: ActiveServer | None
    helm_smtp: HelmSmtp | None
    secrets: dict[str, SecretState]
    last_test: MailResult | None
    last_send: MailResult | None
    secret_expiry: SecretExpiry | None


def _stored_setup(stored: StoredSection) -> MailTransportSettings:
    try:
        return MailTransportSettings.model_validate(stored.value)
    except ValidationError:  # a row no writer of ours could have produced: show it as unset
        return MailTransportSettings()


def _server_from_facts(facts: MailServiceFacts | None) -> ActiveServer | None:
    if facts is None or facts.smtp.host is None:
        return None
    return ActiveServer("smtp", host=facts.smtp.host, port=facts.smtp.port, tls=facts.smtp.tls)


def _active_server(
    setup: MailTransportSettings, facts: MailServiceFacts | None, *, stored_in_force: bool
) -> ActiveServer | None:
    if stored_in_force:
        if setup.provider == "smtp" and setup.smtp is not None:
            return ActiveServer(
                "smtp", host=setup.smtp.host, port=setup.smtp.port, tls=setup.smtp.tls
            )
        if setup.provider == "graph" and setup.graph is not None:
            return ActiveServer("graph", mailbox=setup.graph.mailbox)
    return _server_from_facts(facts)


def _secret_states(
    envelopes: Mapping[str, Mapping[str, Any]], facts: MailServiceFacts | None
) -> dict[str, SecretState]:
    """A stored envelope the mail service cannot open (its key id is unknown to it) is
    ``unreadable``; with no facts there is nothing to compare against, so it counts as ``set``."""
    states: dict[str, SecretState] = {}
    for slot in SECRET_SLOTS:
        envelope = envelopes.get(slot)
        if envelope is None:
            states[slot] = "not-set"
        elif facts is not None and envelope.get("kid") not in facts.key_ids:
            states[slot] = "unreadable"
        else:
            states[slot] = "set"
    return states


def _result(outcome: str | None, at: datetime | None) -> MailResult | None:
    return None if outcome is None else MailResult(outcome, at)


def _expiry(setup: MailTransportSettings, today: date) -> SecretExpiry | None:
    if setup.provider != "graph" or setup.graph is None or setup.graph.secret_expires_at is None:
        return None
    days_left = (setup.graph.secret_expires_at - today).days
    return SecretExpiry(setup.graph.secret_expires_at, days_left, expiry_level(days_left))


async def mail_state(
    session: AsyncSession,
    stored: StoredSection,
    facts: MailServiceFacts | None,
    today: date,
) -> MailStateView:
    """The state of the mail setup. ``today`` is identity's UTC date: the expiry level changes at
    midnight UTC, not in the admin's time zone."""
    setup = _stored_setup(stored)
    envelopes = {
        row.name: dict(row.envelope)
        for row in (
            await session.execute(select(PlatformSecret).where(PlatformSecret.section == SECTION))
        )
        .scalars()
        .all()
    }
    status = (
        await session.execute(select(MailStatus).where(MailStatus.id == 1))
    ).scalar_one_or_none()

    mailpit = facts is not None and facts.mode == "mailpit"
    helm = facts is not None and facts.mode == "helm"
    stored_setup = setup.provider is not None
    # Mailpit wins over everything; Helm management keeps a stored setup out of use.
    stored_in_force = stored_setup and not helm and not mailpit
    source: Literal["helm", "admin", "default"] = "admin" if stored_setup else "default"
    if helm:
        source = "helm"
    method: Literal["smtp", "graph", "mailpit"]
    if mailpit:
        method = "mailpit"
    elif stored_in_force and setup.provider is not None:
        method = setup.provider
    else:
        method = "smtp"
    return MailStateView(
        source=source,
        active_method=method,
        managed_by_helm=helm,
        mailpit_evaluation=mailpit,
        mail_service_reachable=facts is not None,
        active_server=_active_server(setup, facts, stored_in_force=stored_in_force),
        helm_smtp=(
            HelmSmtp(
                facts.smtp.host,
                facts.smtp.port,
                facts.smtp.tls,
                facts.smtp.username,
                facts.smtp.password_set,
            )
            if helm and facts is not None
            else None
        ),
        secrets=_secret_states(envelopes, facts),
        last_test=(
            _result(status.last_test_outcome, status.last_test_at) if status is not None else None
        ),
        last_send=(
            _result(status.last_send_outcome, status.last_send_at) if status is not None else None
        ),
        secret_expiry=_expiry(setup, today),
    )
