"""One dispatch for sending: the SMTP transport and the Microsoft Graph transport.

``deliver`` is the only place that chooses a transport. Every failure leaves it as a
:class:`DeliveryFailed` carrying one code of the closed ``MailOutcome`` set and nothing else: no
server reply, host, address, subject or exception text can travel with it, so a problem body or a
log line built from it cannot leak them.

This module imports neither ``smtp`` nor ``graph`` at module level: both import
:class:`DeliveryFailed` and :class:`MailMessage` from here, and the dispatch reaches them when it
runs.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
from dc_core.mail import MAIL_FAILURE_CODES, MailOutcome, MailSendOut

from dc_mail.settings import MailSettings

if TYPE_CHECKING:
    from dc_mail.effective import EffectiveMailConfig
    from dc_mail.graph import GraphTransport


@dataclass(frozen=True)
class MailMessage:
    """One message as the dispatch sees it. The sender is resolved by the service, never by the
    caller."""

    to: Sequence[str]
    subject: str
    text: str
    from_name: str | None
    from_address: str


class DeliveryFailed(Exception):  # noqa: N818 - name fixed by the plan interface
    """Mail was not delivered. ``code`` is one failure code of ``dc_core.mail.MailOutcome``."""

    def __init__(self, code: MailOutcome) -> None:
        if code not in MAIL_FAILURE_CODES:
            raise ValueError(f"not a mail failure code: {code!r}") from None
        super().__init__(code)
        self.code: MailOutcome = code


@dataclass(frozen=True)
class Transports:
    """The transports that need long-lived state. SMTP opens a connection per send."""

    graph: GraphTransport
    settings: MailSettings


def build_transports(settings: MailSettings, http: httpx.AsyncClient) -> Transports:
    """The transports of one running service (built in the lifespan, reused by every send)."""
    from dc_mail.graph import GraphTransport

    return Transports(graph=GraphTransport(settings, http), settings=settings)


async def deliver(
    effective: EffectiveMailConfig, message: MailMessage, transports: Transports
) -> MailSendOut:
    """Send ``message`` through the provider of ``effective``.

    A refused recipient is a count in the answer, not an error. Anything that stops the send
    raises :class:`DeliveryFailed`.
    """
    if effective.provider == "graph":
        if effective.graph_target is None or effective.secret is None:
            raise DeliveryFailed("incomplete")
        return await transports.graph.send(effective.graph_target, effective.secret, message)
    if effective.connection is None:
        raise DeliveryFailed("incomplete")
    from dc_mail.smtp import render, send

    wire = render(message)
    if effective.source != "admin":
        # The Helm/env default and the Mailpit path are operator-controlled destinations.
        return await send(effective.connection, wire, message.to)
    # An admin-set host is untrusted: resolve it fresh, refuse the whole host if any answer is
    # denied, and connect only to the validated addresses (the certificate is still checked
    # against the host name).
    from dc_mail.guards import resolve_destination

    settings = transports.settings
    connection = effective.connection
    addresses = await resolve_destination(
        connection.host,
        connection.port,
        allowed_hosts=settings.mail_allowed_hosts,
        allowed_ports=settings.mail_allowed_ports,
        timeout_s=connection.timeout_s,
    )
    return await send(connection, wire, message.to, pinned_ips=addresses)
