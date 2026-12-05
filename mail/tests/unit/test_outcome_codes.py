"""The closed failure vocabulary: one classify mapping and one transport dispatch."""

from __future__ import annotations

import smtplib
import ssl
from typing import Any

import httpx
import pytest
from dc_core.mail import MAIL_FAILURE_CODES, MailGraphConfig, MailSendOut
from dc_mail.effective import EffectiveMailConfig
from dc_mail.graph import GraphTransport
from dc_mail.settings import MailSettings
from dc_mail.smtp import SmtpConnection, SmtpUnavailable, classify
from dc_mail.transport import (
    DeliveryFailed,
    MailMessage,
    Transports,
    build_transports,
    deliver,
)

pytestmark = pytest.mark.unit

MESSAGE = MailMessage(["a@example.test"], "subject", "text", None, "dc@example.test")
GRAPH = MailGraphConfig(tenant_id="t", client_id="c", mailbox="no-reply@example.test")


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (smtplib.SMTPAuthenticationError(535, b"bad login"), "credentials-rejected"),
        (smtplib.SMTPNotSupportedError("STARTTLS not supported"), "tls-required"),
        (ssl.SSLCertVerificationError("hostname mismatch"), "tls-failed"),
        (ssl.SSLError("handshake failure"), "tls-failed"),
        (ConnectionRefusedError(), "connection-failed"),
        (TimeoutError(), "connection-failed"),
        (smtplib.SMTPServerDisconnected("gone"), "connection-failed"),
        (smtplib.SMTPConnectError(421, b"busy at greeting"), "connection-failed"),
        (OSError("network unreachable"), "connection-failed"),
        (smtplib.SMTPResponseException(421, b"try later"), "server-busy"),
        (smtplib.SMTPResponseException(452, b"insufficient storage"), "server-busy"),
        (smtplib.SMTPSenderRefused(450, b"mailbox busy", "x@example.test"), "server-busy"),
        (smtplib.SMTPResponseException(550, b"no such user"), "server-rejected"),
        (smtplib.SMTPDataError(554, b"rejected as spam"), "server-rejected"),
        (smtplib.SMTPHeloError(503, b"bad sequence"), "server-rejected"),
        (smtplib.SMTPException("something else"), "server-rejected"),
        (smtplib.SMTPRecipientsRefused({}), "server-rejected"),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, BaseException) else str(value),
)
def test_every_exception_class_and_smtp_code_family_has_one_closed_code(
    exc: BaseException, code: str
) -> None:
    result = classify(exc)
    assert result == code
    assert result in MAIL_FAILURE_CODES


def test_a_rejected_login_is_distinct_from_the_transient_failures() -> None:
    rejected = classify(smtplib.SMTPAuthenticationError(535, b"x"))
    transient = {
        classify(ConnectionRefusedError()),
        classify(smtplib.SMTPResponseException(421, b"")),
    }
    assert rejected == "credentials-rejected"
    assert rejected not in transient
    assert transient == {"connection-failed", "server-busy"}


def test_a_delivery_failure_carries_only_a_closed_code() -> None:
    exc = SmtpUnavailable("tls-failed")
    assert isinstance(exc, DeliveryFailed)
    assert exc.code == "tls-failed"
    assert str(exc) == "tls-failed"
    with pytest.raises(ValueError, match="not a mail failure code"):
        DeliveryFailed("accepted")
    with pytest.raises(ValueError, match="not a mail failure code"):
        DeliveryFailed("smtp-421")  # type: ignore[arg-type]


class _SpyGraph:
    def __init__(self) -> None:
        self.calls: list[tuple[MailGraphConfig, str, MailMessage]] = []

    async def send(self, target: MailGraphConfig, secret: str, message: MailMessage) -> MailSendOut:
        self.calls.append((target, secret, message))
        return MailSendOut(accepted=1, refused=0)


def _transports(graph: Any) -> Transports:
    return Transports(graph=graph, settings=MailSettings())


async def test_deliver_with_graph_calls_the_graph_transport() -> None:
    graph = _SpyGraph()
    effective = EffectiveMailConfig(
        source="admin", provider="graph", graph_target=GRAPH, secret="client-secret"
    )
    result = await deliver(effective, MESSAGE, _transports(graph))
    assert result == MailSendOut(accepted=1, refused=0)
    assert graph.calls == [(GRAPH, "client-secret", MESSAGE)]


async def test_a_graph_send_whose_token_endpoint_fails_is_a_closed_code() -> None:
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    transports = build_transports(MailSettings(), http)
    assert isinstance(transports.graph, GraphTransport)
    effective = EffectiveMailConfig(
        source="admin", provider="graph", graph_target=GRAPH, secret="client-secret"
    )
    with pytest.raises(DeliveryFailed) as caught:
        await deliver(effective, MESSAGE, transports)
    assert caught.value.code == "graph-unreachable"
    await http.aclose()


@pytest.mark.parametrize(
    "effective",
    [
        EffectiveMailConfig(source="admin", provider="graph", graph_target=GRAPH, secret=None),
        EffectiveMailConfig(source="admin", provider="graph", graph_target=None, secret="x"),
        EffectiveMailConfig(source="default", provider="smtp", connection=None),
    ],
    ids=["graph-no-secret", "graph-no-target", "smtp-no-connection"],
)
async def test_a_setup_without_its_parts_is_incomplete(effective: EffectiveMailConfig) -> None:
    transports = _transports(_SpyGraph())
    with pytest.raises(DeliveryFailed) as caught:
        await deliver(effective, MESSAGE, transports)
    assert caught.value.code == "incomplete"


async def test_deliver_with_smtp_sends_from_the_resolved_sender(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Any] = []

    async def _send(connection: SmtpConnection, message: Any, recipients: Any) -> MailSendOut:
        sent.append((connection, message, list(recipients)))
        return MailSendOut(accepted=1, refused=0)

    monkeypatch.setattr("dc_mail.smtp.send", _send)
    connection = SmtpConnection("relay.example.test", 587, "starttls", None, None, 5.0)
    effective = EffectiveMailConfig(source="default", provider="smtp", connection=connection)
    named = MailMessage(["a@example.test"], "s", "t", "Contractum", "dc@example.test")
    await deliver(effective, named, _transports(_SpyGraph()))
    ((used, wire, recipients),) = sent
    assert used is connection
    assert recipients == ["a@example.test"]
    assert wire["From"] == "Contractum <dc@example.test>"
    assert wire["To"] == "a@example.test"
    assert wire["Subject"] == "s"


def test_login_not_offered_is_a_refusal_not_a_missing_tls_upgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dc_mail import smtp

    class _NoLogin:
        def __enter__(self) -> _NoLogin:
            return self

        def __exit__(self, *exc_info: object) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            raise smtplib.SMTPNotSupportedError("SMTP AUTH extension not supported by server.")

    monkeypatch.setattr(smtp, "_connect", lambda *args: _NoLogin())
    connection = SmtpConnection("relay.example.test", 587, "starttls", "u", "p", 5.0)
    message = smtp.render(MESSAGE)
    with pytest.raises(smtplib.SMTPException) as caught:
        smtp._send_sync(connection, message, ["a@example.test"])
    assert not isinstance(caught.value, smtplib.SMTPNotSupportedError)
    assert classify(caught.value) == "server-rejected"
