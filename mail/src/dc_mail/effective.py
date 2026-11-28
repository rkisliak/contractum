"""The effective mail setup of one send: the environment default or the admin's stored setup.

A stored provider means the whole transport, secret included, comes from the store; the
``DC_SMTP_*`` values are used only when nothing is stored. The sealed password is opened here, in
memory, against the destination identity served, so an envelope that does not belong to that
destination (a changed host, port, TLS mode or user name) is refused before any connection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from dc_core.mail import MailGraphConfig, MailTransportConfigOut
from dc_core.secret_box import SecretUnreadable, destination_of, open_secret

from dc_mail.keyring import PrivateKeyRing
from dc_mail.settings import MailSettings
from dc_mail.smtp import SmtpConnection, connection_from_settings


class EffectiveConfigError(Exception):
    """The stored setup cannot be used. ``code`` is a closed outcome code, never a value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class EffectiveMailConfig:
    source: Literal["default", "admin"]
    provider: Literal["smtp", "graph"]
    connection: SmtpConnection | None = None
    graph_target: MailGraphConfig | None = None
    secret: str | None = field(default=None, repr=False)


def resolve_effective(
    settings: MailSettings, fetched: MailTransportConfigOut, keyring: PrivateKeyRing
) -> EffectiveMailConfig:
    """``default`` from ``DC_SMTP_*`` when nothing is stored, else ``admin`` from the store."""
    if fetched.provider is None:
        return EffectiveMailConfig(
            source="default", provider="smtp", connection=connection_from_settings(settings)
        )
    if fetched.secret is None:
        raise EffectiveConfigError("incomplete")
    if fetched.provider == "smtp":
        if fetched.smtp is None:
            raise EffectiveConfigError("incomplete")
        target = fetched.smtp
        password = _open("smtp_password", fetched, "smtp", target.model_dump(), keyring)
        return EffectiveMailConfig(
            source="admin",
            provider="smtp",
            connection=SmtpConnection(
                host=target.host,
                port=target.port,
                tls=target.tls,
                username=target.username,
                password=password,
                timeout_s=settings.smtp_timeout_s,
            ),
        )
    if fetched.graph is None:
        raise EffectiveConfigError("incomplete")
    graph = fetched.graph
    secret = _open("graph_client_secret", fetched, "graph", graph.model_dump(), keyring)
    return EffectiveMailConfig(source="admin", provider="graph", graph_target=graph, secret=secret)


def _open(
    slot: str,
    fetched: MailTransportConfigOut,
    provider: str,
    target: dict[str, object],
    keyring: PrivateKeyRing,
) -> str:
    assert fetched.secret is not None  # noqa: S101 - checked by the caller
    try:
        return open_secret(
            keyring.keys(),
            slot,
            fetched.secret.model_dump(),
            destination_of(provider, target),
        )
    except SecretUnreadable:
        raise EffectiveConfigError("secret-unreadable") from None
