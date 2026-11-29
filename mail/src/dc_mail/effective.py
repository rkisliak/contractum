"""The effective mail setup of one send, chosen in a fixed order.

1. Mailpit evaluation: ``DC_SMTP_*`` (the bundled catcher). Identity is never asked.
2. Helm management: ``DC_SMTP_*`` (the Helm values, password included). Identity is never asked.
3. A stored admin setup: the whole transport, secret included, comes from the store.
4. Nothing stored: the ``DC_SMTP_*`` default.

Each source is used whole. The Helm password is never combined with a stored host, and a stored
setup that cannot be used is a refusal, never a quiet fall back to ``DC_SMTP_*``. The sealed
password is opened here, in memory, against the destination identity served, so an envelope that
does not belong to that destination (a changed host, port, TLS mode or user name) is refused
before any connection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from dc_core.mail import MailGraphConfig, MailTransportConfigOut
from dc_core.secret_box import SecretUnreadable, destination_of, open_secret

from dc_mail.keyring import PrivateKeyRing
from dc_mail.settings import MailSettings
from dc_mail.smtp import SmtpConnection, connection_from_settings
from dc_mail.transport import DeliveryFailed


class EffectiveConfigError(DeliveryFailed):
    """The stored setup cannot be used. ``code`` is a closed failure code, never a value."""


@dataclass(frozen=True)
class EffectiveMailConfig:
    source: Literal["mailpit", "helm", "admin", "default"]
    provider: Literal["smtp", "graph"]
    connection: SmtpConnection | None = None
    graph_target: MailGraphConfig | None = None
    secret: str | None = field(default=None, repr=False)
    # The ETag of the answer this was built from (None for mailpit and helm, which never ask).
    etag: str | None = None


def resolve_effective(
    settings: MailSettings,
    fetched: MailTransportConfigOut | None,
    keyring: PrivateKeyRing,
    *,
    etag: str | None = None,
) -> EffectiveMailConfig:
    """The setup of one send. ``fetched`` is identity's answer; it is ``None`` exactly when the
    mode is ``mailpit`` or ``helm`` (identity is not asked then)."""
    mode = settings.mail_mode
    if mode != "open":
        return EffectiveMailConfig(
            source=mode, provider="smtp", connection=connection_from_settings(settings)
        )
    if fetched is None:
        raise EffectiveConfigError("config-unavailable")
    if fetched.provider is None:
        return EffectiveMailConfig(
            source="default",
            provider="smtp",
            connection=connection_from_settings(settings),
            etag=etag,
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
            etag=etag,
        )
    if fetched.graph is None:
        raise EffectiveConfigError("incomplete")
    graph = fetched.graph
    secret = _open("graph_client_secret", fetched, "graph", graph.model_dump(), keyring)
    return EffectiveMailConfig(
        source="admin", provider="graph", graph_target=graph, secret=secret, etag=etag
    )


def _open(
    slot: str,
    fetched: MailTransportConfigOut,
    provider: str,
    target: dict[str, object],
    keyring: PrivateKeyRing,
) -> str:
    assert fetched.secret is not None  # noqa: S101 - checked by the caller
    keys = keyring.keys()
    if fetched.secret.kid not in keys:
        # A key may have been added since the last look (a rotation): look once, now.
        keys = keyring.refresh()
    try:
        return open_secret(
            keys,
            slot,
            fetched.secret.model_dump(),
            destination_of(provider, target),
        )
    except SecretUnreadable:
        raise EffectiveConfigError("secret-unreadable") from None
