"""SMTP delivery: one plain-text message, stdlib ``smtplib`` in a worker thread, no retries.

Nothing here logs or raises with the password, the addresses, the subject or the body: a failure
is reported as one closed code on :class:`SmtpUnavailable` and nothing else. :func:`classify` is
the only place that maps an SMTP or socket exception to a code.
"""

from __future__ import annotations

import asyncio
import re
import smtplib
import ssl
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from typing import Any, cast

from dc_core.mail import MailOutcome, MailSendOut

from dc_mail.settings import MailSettings
from dc_mail.transport import DeliveryFailed, MailMessage


@dataclass(frozen=True)
class SmtpConnection:
    """Everything one SMTP send needs, from either source (``DC_SMTP_*`` or the admin's setup).

    ``tls`` is ``none`` only for the environment source (the settings validator limits it to
    internal hosts without a login); a stored setup is ``starttls`` or ``implicit``. The password
    is plaintext in memory only and never shown by ``repr``.
    """

    host: str
    port: int
    tls: str
    username: str | None
    password: str | None = field(repr=False)
    timeout_s: float


def connection_from_settings(settings: MailSettings) -> SmtpConnection:
    """The environment source: ``DC_SMTP_*`` and the mounted ``smtp_password`` secret."""
    return SmtpConnection(
        host=settings.smtp_host or "",
        port=settings.smtp_port,
        tls=settings.smtp_tls,
        username=settings.smtp_username,
        password=settings.smtp_password.get_secret_value() if settings.smtp_password else None,
        timeout_s=settings.smtp_timeout_s,
    )


class SmtpUnavailable(DeliveryFailed):
    """Mail cannot be delivered over SMTP right now. ``code`` is a closed failure code, never
    anything the caller sent or the server answered."""

    def __init__(self, code: MailOutcome) -> None:
        super().__init__(code)


def classify(exc: BaseException) -> MailOutcome:
    """The one mapping from an SMTP or socket exception to a closed failure code.

    The order matters: several of these classes inherit from each other (a certificate error is an
    ``ssl.SSLError`` and an ``OSError``, a failed login is an ``SMTPResponseException``, and every
    ``SMTPException`` is an ``OSError``).
    """
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "credentials-rejected"
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "tls-required"
    if isinstance(exc, ssl.SSLError):  # includes SSLCertVerificationError
        return "tls-failed"
    if isinstance(exc, smtplib.SMTPServerDisconnected | smtplib.SMTPConnectError):
        return "connection-failed"
    if isinstance(exc, smtplib.SMTPResponseException):
        return "server-busy" if 400 <= exc.smtp_code < 500 else "server-rejected"
    if isinstance(exc, smtplib.SMTPException):
        return "server-rejected"
    # Not an SMTP error, so a socket one: refused, reset, unreachable, timed out (TimeoutError).
    # smtplib.SMTPException is itself an OSError, which is why it is handled above.
    return "connection-failed" if isinstance(exc, OSError) else "server-rejected"


def render(message: MailMessage) -> EmailMessage:
    """The wire message: From is the service's resolved sender, never the caller's."""
    email = EmailMessage()
    email["From"] = (
        formataddr((message.from_name, message.from_address))
        if message.from_name
        else message.from_address
    )
    email["To"] = ", ".join(message.to)
    email["Subject"] = message.subject
    email["Date"] = formatdate(usegmt=True)
    email["Message-ID"] = make_msgid(domain=message.from_address.rpartition("@")[2] or None)
    email.set_content(message.text)
    return email


def verified_tls_context() -> ssl.SSLContext:
    """The ONE TLS context of the mail service, for implicit TLS and STARTTLS alike.

    The server certificate is always verified against the system trust store and must match the
    host name, and nothing older than TLS 1.2 is spoken. Both properties are set explicitly so a
    change of the library defaults can never loosen them.
    """
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class PinnedSMTP(smtplib.SMTP):
    """``smtplib.SMTP`` that dials one validated address but keeps the original host name.

    ``self._host`` stays the name the admin entered, so STARTTLS verifies the certificate against
    that name while the TCP connection goes only to ``pinned_ip`` (no second DNS lookup can
    redirect it). ``_get_socket`` is a private hook of ``smtplib``; a test pins its existence.
    """

    def __init__(self, host: str, port: int, *, pinned_ip: str, **kwargs: Any) -> None:
        self._pinned_ip = pinned_ip  # before super().__init__, which connects
        super().__init__(host, port, **kwargs)

    def _get_socket(self, host: str, port: int, timeout: float | None) -> Any:
        # typeshed does not declare the private hook, hence the cast.
        return cast(Any, super())._get_socket(self._pinned_ip, port, timeout)


class PinnedSMTP_SSL(smtplib.SMTP_SSL):  # noqa: N801 - mirrors smtplib.SMTP_SSL
    """Implicit TLS to one validated address, with the handshake verified against the host name
    (``SMTP_SSL`` wraps the socket with ``server_hostname=self._host``)."""

    def __init__(self, host: str, port: int, *, pinned_ip: str, **kwargs: Any) -> None:
        self._pinned_ip = pinned_ip  # before super().__init__, which connects
        super().__init__(host, port, **kwargs)

    def _get_socket(self, host: str, port: int, timeout: float | None) -> Any:
        # typeshed does not declare the private hook, hence the cast.
        return cast(Any, super())._get_socket(self._pinned_ip, port, timeout)


_HELO_NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")


def _local_hostname(message: EmailMessage) -> str:
    """The name for EHLO: the From address's domain, else ``localhost``. Passing one explicitly
    keeps ``smtplib`` from calling ``socket.getfqdn`` (a blocking reverse lookup)."""
    _, at, domain = parseaddr(str(message["From"] or ""))[1].rpartition("@")
    domain = domain.lower() if at else ""
    return domain if _HELO_NAME_RE.fullmatch(domain) else "localhost"


def _connect(
    connection: SmtpConnection,
    context: ssl.SSLContext,
    local_hostname: str = "localhost",
    pinned_ip: str | None = None,
) -> smtplib.SMTP:
    """Open the connection for the configured TLS mode; every TLS mode uses ``context``.

    With ``pinned_ip`` the socket goes to that address and the certificate is still checked
    against ``connection.host``.
    """
    host, port, timeout = connection.host, connection.port, connection.timeout_s
    if connection.tls == "implicit":
        if pinned_ip is not None:
            return PinnedSMTP_SSL(
                host,
                port,
                pinned_ip=pinned_ip,
                local_hostname=local_hostname,
                timeout=timeout,
                context=context,
            )
        return smtplib.SMTP_SSL(
            host, port, local_hostname=local_hostname, timeout=timeout, context=context
        )
    client: smtplib.SMTP
    if pinned_ip is not None:
        client = PinnedSMTP(
            host, port, pinned_ip=pinned_ip, local_hostname=local_hostname, timeout=timeout
        )
    else:
        client = smtplib.SMTP(host, port, local_hostname=local_hostname, timeout=timeout)
    if connection.tls == "starttls":
        try:
            client.starttls(context=context)
        except BaseException:
            client.close()
            raise
    # tls == "none" (the plaintext dev mode): reachable only for a host the MailSettings
    # validator accepted (loopback, single-label or cluster .svc name) and never with credentials.
    return client


def _send_sync(
    connection: SmtpConnection,
    message: EmailMessage,
    recipients: Sequence[str],
    pinned_ips: Sequence[str] | None = None,
) -> dict[str, tuple[int, bytes]]:
    local_hostname = _local_hostname(message)
    context = verified_tls_context()
    smtp = _first_connection(connection, context, local_hostname, pinned_ips)
    with smtp:
        if connection.username and connection.password:
            try:
                smtp.login(connection.username, connection.password)
            except smtplib.SMTPNotSupportedError:
                # The server offers no login. That is a refusal, not a missing TLS upgrade.
                raise smtplib.SMTPException("login not offered") from None
        return smtp.send_message(message, to_addrs=list(recipients))


def _first_connection(
    connection: SmtpConnection,
    context: ssl.SSLContext,
    local_hostname: str,
    pinned_ips: Sequence[str] | None,
) -> smtplib.SMTP:
    """The first validated address that accepts a connection, in order.

    Only a plain socket failure (refused, unreachable, timed out) moves on to the next address. A
    server that answered, a failed handshake or a missing STARTTLS offer ends the attempt, so the
    outcome is the one the first reachable server gave.
    """
    if pinned_ips is None:
        return _connect(connection, context, local_hostname)
    failure: OSError | None = None
    for address in pinned_ips:
        try:
            return _connect(connection, context, local_hostname, address)
        except smtplib.SMTPException, ssl.SSLError:
            raise
        except OSError as exc:
            failure = exc
    raise failure if failure is not None else ConnectionRefusedError()


def _deferred(refusals: Mapping[str, tuple[int, bytes]]) -> int:
    """How many refusals are temporary (SMTP 4xx), so a later attempt could still succeed."""
    return sum(1 for code, _reply in refusals.values() if 400 <= code < 500)


async def send(
    connection: SmtpConnection,
    message: EmailMessage,
    recipients: Sequence[str],
    *,
    pinned_ips: Sequence[str] | None = None,
) -> MailSendOut:
    """Send ``message`` to ``recipients``; a refused recipient is a count, not an error.

    With ``pinned_ips`` (the validated addresses of an admin-set host) the connection goes only to
    those, tried in order; without it the host name is resolved by ``smtplib`` as before.
    """
    if not connection.host:
        raise SmtpUnavailable("smtp-not-configured")
    try:
        refused = await asyncio.to_thread(_send_sync, connection, message, recipients, pinned_ips)
    except smtplib.SMTPRecipientsRefused as exc:
        return MailSendOut(accepted=0, refused=len(recipients), deferred=_deferred(exc.recipients))
    except (smtplib.SMTPException, OSError) as exc:
        raise SmtpUnavailable(classify(exc)) from None
    return MailSendOut(
        accepted=len(recipients) - len(refused),
        refused=len(refused),
        deferred=_deferred(refused),
    )
