"""IP-pinned SMTP with verified TLS, proven against an in-process TLS SMTP server.

The sink presents a certificate for ``mail.test`` issued by a throwaway CA that the test trusts
through ``SSL_CERT_FILE``. The host name ``mail.test`` never resolves: the connection only ever
goes to the pinned address.
"""

from __future__ import annotations

import secrets
import smtplib
import socket
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from dc_core.mail import MailSendOut
from dc_mail import guards
from dc_mail.effective import EffectiveMailConfig
from dc_mail.settings import MailSettings
from dc_mail.smtp import SmtpConnection, SmtpUnavailable, render, send
from dc_mail.transport import DeliveryFailed, MailMessage, Transports, deliver
from smtp_tls_sink import TestCa, TlsSmtpSink, make_test_ca

pytestmark = pytest.mark.unit

NAME = "mail.test"
MESSAGE = MailMessage(["a@example.test"], "subject", "text", None, "dc@example.test")


@pytest.fixture(scope="module")
def test_ca() -> TestCa:
    return make_test_ca(NAME)


@pytest.fixture
def trust_test_ca(test_ca: TestCa, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Trust the test CA for this test, through the variable OpenSSL reads."""
    monkeypatch.setenv("SSL_CERT_FILE", str(test_ca.write_ca(tmp_path)))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)


@pytest.fixture
def make_sink(test_ca: TestCa, tmp_path: Path) -> Iterator[Callable[..., TlsSmtpSink]]:
    started: list[TlsSmtpSink] = []

    def _make(**kwargs: Any) -> TlsSmtpSink:
        sink = TlsSmtpSink(
            server_context=test_ca.server_context(tmp_path),
            password=kwargs.pop("password", secrets.token_urlsafe(12)),
            **kwargs,
        )
        sink.start()
        started.append(sink)
        return sink

    yield _make
    for sink in started:
        sink.stop()


@pytest.fixture(autouse=True)
def no_reverse_lookup(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``socket.getfqdn`` must never run (EHLO name is explicit) and every dial is recorded."""

    def _boom(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("socket.getfqdn must not be called")

    monkeypatch.setattr(socket, "getfqdn", _boom)
    dialled: list[str] = []
    real = socket.getaddrinfo

    def _record(host: Any, *args: Any, **kwargs: Any) -> Any:
        dialled.append(str(host))
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _record)
    return dialled


def _connection(
    sink: TlsSmtpSink, tls: str, *, host: str = NAME, password: str | None = None
) -> SmtpConnection:
    return SmtpConnection(host, sink.port, tls, sink.username, password or sink.password, 5.0)


async def _send(
    connection: SmtpConnection, pinned: Sequence[str] | None = ("127.0.0.1",)
) -> MailSendOut:
    return await send(connection, render(MESSAGE), MESSAGE.to, pinned_ips=pinned)


@pytest.mark.usefixtures("trust_test_ca")
@pytest.mark.parametrize("mode", ["starttls", "implicit"])
async def test_tls_with_a_matching_name_logs_in_and_delivers_to_the_pinned_address(
    mode: str, make_sink: Callable[..., TlsSmtpSink], no_reverse_lookup: list[str]
) -> None:
    sink = make_sink(mode=mode)
    result = await _send(_connection(sink, mode))
    assert result == MailSendOut(accepted=1, refused=0)
    ((sender, rcpts, data),) = sink.messages
    assert sender == "dc@example.test"
    assert rcpts == ["a@example.test"]
    assert b"Subject: subject" in data
    assert sink.peers == ["127.0.0.1"]
    assert NAME not in no_reverse_lookup  # the name was never resolved: the socket is pinned


@pytest.mark.usefixtures("trust_test_ca")
@pytest.mark.parametrize("mode", ["starttls", "implicit"])
async def test_a_certificate_for_another_name_is_tls_failed_and_nothing_is_delivered(
    mode: str, make_sink: Callable[..., TlsSmtpSink]
) -> None:
    sink = make_sink(mode=mode)
    connection = _connection(sink, mode, host="other.test")
    with pytest.raises(SmtpUnavailable) as caught:
        await _send(connection)
    assert caught.value.code == "tls-failed"
    assert sink.messages == []


@pytest.mark.usefixtures("trust_test_ca")
async def test_an_untrusted_certificate_authority_is_tls_failed(
    make_sink: Callable[..., TlsSmtpSink], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("SSL_CERT_FILE", str(make_test_ca(NAME).write_ca(other)))
    sink = make_sink(mode="starttls")
    connection = _connection(sink, "starttls")
    with pytest.raises(SmtpUnavailable) as caught:
        await _send(connection)
    assert caught.value.code == "tls-failed"
    assert sink.messages == []


@pytest.mark.usefixtures("trust_test_ca")
async def test_a_server_without_starttls_is_tls_required_and_no_login_is_sent(
    make_sink: Callable[..., TlsSmtpSink],
) -> None:
    sink = make_sink(mode="starttls", offer_starttls=False)
    connection = _connection(sink, "starttls")
    with pytest.raises(SmtpUnavailable) as caught:
        await _send(connection)
    assert caught.value.code == "tls-required"
    assert sink.messages == []


@pytest.mark.usefixtures("trust_test_ca")
@pytest.mark.parametrize("mode", ["starttls", "implicit"])
async def test_a_wrong_password_is_credentials_rejected(
    mode: str, make_sink: Callable[..., TlsSmtpSink]
) -> None:
    sink = make_sink(mode=mode)
    connection = _connection(sink, mode, password="not-the-" + secrets.token_urlsafe(6))
    with pytest.raises(SmtpUnavailable) as caught:
        await _send(connection)
    assert caught.value.code == "credentials-rejected"
    assert sink.messages == []


@pytest.mark.usefixtures("trust_test_ca")
async def test_a_server_that_drops_the_connection_is_connection_failed(
    make_sink: Callable[..., TlsSmtpSink],
) -> None:
    sink = make_sink(mode="starttls", drop_connections=True)
    connection = _connection(sink, "starttls")
    with pytest.raises(SmtpUnavailable) as caught:
        await _send(connection)
    assert caught.value.code == "connection-failed"


@pytest.mark.usefixtures("trust_test_ca")
async def test_a_refused_address_moves_on_to_the_next_validated_one(
    make_sink: Callable[..., TlsSmtpSink],
) -> None:
    sink = make_sink(mode="starttls")
    result = await _send(_connection(sink, "starttls"), pinned=["::1", "127.0.0.1"])
    assert result.accepted == 1
    assert sink.peers == ["127.0.0.1"]


@pytest.mark.usefixtures("trust_test_ca")
async def test_when_no_pinned_address_connects_the_send_is_connection_failed(
    make_sink: Callable[..., TlsSmtpSink],
) -> None:
    sink = make_sink(mode="starttls")
    for pinned in (["::1"], []):
        connection = _connection(sink, "starttls")
        with pytest.raises(SmtpUnavailable) as caught:
            await _send(connection, pinned=pinned)
        assert caught.value.code == "connection-failed"
    assert sink.peers == []


@pytest.mark.usefixtures("trust_test_ca")
async def test_a_wrong_name_does_not_move_on_to_the_next_address(
    make_sink: Callable[..., TlsSmtpSink], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dc_mail import smtp

    sink = make_sink(mode="implicit")
    attempts: list[str | None] = []
    real = smtp._connect

    def _counting(*args: Any) -> Any:
        attempts.append(args[3])
        return real(*args)

    monkeypatch.setattr(smtp, "_connect", _counting)
    connection = _connection(sink, "implicit", host="other.test")
    with pytest.raises(SmtpUnavailable) as caught:
        await _send(connection, pinned=["127.0.0.1", "127.0.0.1"])
    assert caught.value.code == "tls-failed"
    assert attempts == ["127.0.0.1"]


@pytest.mark.usefixtures("trust_test_ca")
async def test_ehlo_names_the_from_domain_or_localhost(
    make_sink: Callable[..., TlsSmtpSink],
) -> None:
    sink = make_sink(mode="starttls")
    await _send(_connection(sink, "starttls"))
    bare = MailMessage(["a@example.test"], "s", "t", None, "no-domain")
    await send(_connection(sink, "starttls"), render(bare), bare.to, pinned_ips=["127.0.0.1"])
    # EHLO runs before and after the upgrade, so each send names itself twice.
    assert sink.ehlo_names == ["example.test"] * 2 + ["localhost"] * 2


def test_the_private_smtplib_hook_the_pinning_relies_on_exists() -> None:
    assert callable(getattr(smtplib.SMTP, "_get_socket", None))
    assert callable(getattr(smtplib.SMTP_SSL, "_get_socket", None))


# --- the dispatch: only an admin-set host is resolved and pinned ---------------------------------


class _SendSpy:
    def __init__(self) -> None:
        self.calls: list[tuple[SmtpConnection, Any]] = []

    async def __call__(
        self,
        connection: SmtpConnection,
        message: Any,
        recipients: Any,
        *,
        pinned_ips: Sequence[str] | None = None,
    ) -> MailSendOut:
        self.calls.append((connection, pinned_ips))
        return MailSendOut(accepted=1, refused=0)


def _transports(**settings: Any) -> Transports:
    return Transports(graph=None, settings=MailSettings(**settings))  # type: ignore[arg-type]


async def test_an_admin_source_is_resolved_once_per_send_and_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy, asked = _SendSpy(), []

    async def _resolve(host: str, port: int, **kwargs: Any) -> list[str]:
        asked.append((host, port, kwargs["allowed_hosts"], list(kwargs["allowed_ports"])))
        return ["10.0.0.9", "10.0.0.10"]

    monkeypatch.setattr(guards, "resolve_destination", _resolve)
    monkeypatch.setattr("dc_mail.smtp.send", spy)
    connection = SmtpConnection("relay.example.test", 2525, "starttls", "u", "p", 5.0)
    effective = EffectiveMailConfig(source="admin", provider="smtp", connection=connection)
    transports = _transports(mail_allowed_hosts=["relay.example.test"])
    for _ in range(2):
        await deliver(effective, MESSAGE, transports)
    assert asked == [("relay.example.test", 2525, ["relay.example.test"], [25, 465, 587, 2525])] * 2
    assert spy.calls == [(connection, ["10.0.0.9", "10.0.0.10"])] * 2


async def test_a_default_source_is_never_resolved_or_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _SendSpy()

    async def _forbidden(*args: Any, **kwargs: Any) -> list[str]:
        raise AssertionError("an operator-controlled destination must not be guarded")

    monkeypatch.setattr(guards, "resolve_destination", _forbidden)
    monkeypatch.setattr("dc_mail.smtp.send", spy)
    connection = SmtpConnection("mailpit", 1025, "none", None, None, 5.0)
    effective = EffectiveMailConfig(source="default", provider="smtp", connection=connection)
    await deliver(effective, MESSAGE, _transports())
    assert spy.calls == [(connection, None)]


async def test_an_admin_host_whose_answer_turned_denied_is_refused_before_any_connection(
    monkeypatch: pytest.MonkeyPatch, make_sink: Callable[..., TlsSmtpSink]
) -> None:
    sink = make_sink(mode="plain")
    answers = iter([["10.0.0.9"], ["169.254.169.254"]])

    async def _dns(host: str, port: int) -> Any:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in next(answers)]

    spy = _SendSpy()
    monkeypatch.setattr(guards, "_system_resolver", _dns)
    monkeypatch.setattr("dc_mail.smtp.send", spy)
    connection = SmtpConnection("relay.example.test", 587, "starttls", "u", "p", 5.0)
    effective = EffectiveMailConfig(source="admin", provider="smtp", connection=connection)
    await deliver(effective, MESSAGE, _transports())  # the save-time answer is fine
    transports = _transports()
    with pytest.raises(DeliveryFailed) as caught:  # the answer changed before the next send
        await deliver(effective, MESSAGE, transports)
    assert caught.value.code == "connection-failed"
    assert len(spy.calls) == 1
    assert sink.peers == []


async def test_an_admin_host_on_a_port_off_the_list_never_reaches_the_sender(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _SendSpy()
    monkeypatch.setattr("dc_mail.smtp.send", spy)
    connection = SmtpConnection("relay.example.test", 2524, "starttls", "u", "p", 5.0)
    effective = EffectiveMailConfig(source="admin", provider="smtp", connection=connection)
    transports = _transports()
    with pytest.raises(DeliveryFailed) as caught:
        await deliver(effective, MESSAGE, transports)
    assert caught.value.code == "connection-failed"
    assert spy.calls == []


@pytest.mark.usefixtures("trust_test_ca")
async def test_an_admin_send_end_to_end_checks_the_certificate_against_the_stored_name(
    monkeypatch: pytest.MonkeyPatch, make_sink: Callable[..., TlsSmtpSink]
) -> None:
    sink = make_sink(mode="starttls")

    async def _validated(host: str, port: int, **kwargs: Any) -> list[str]:
        return ["127.0.0.1"]  # the guard itself is covered above; the sink lives on loopback

    monkeypatch.setattr(guards, "resolve_destination", _validated)
    good = EffectiveMailConfig(
        source="admin", provider="smtp", connection=_connection(sink, "starttls")
    )
    assert (await deliver(good, MESSAGE, _transports())).accepted == 1
    wrong = EffectiveMailConfig(
        source="admin", provider="smtp", connection=_connection(sink, "starttls", host="other.test")
    )
    transports = _transports()
    with pytest.raises(DeliveryFailed) as caught:
        await deliver(wrong, MESSAGE, transports)
    assert caught.value.code == "tls-failed"
    assert len(sink.messages) == 1
