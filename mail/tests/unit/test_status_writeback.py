"""The last-send write-back: bounded, throttled, in the background, never in the send's way."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_auth.testing import FakeIssuer
from dc_core.mail import MailOutcome, MailSendOut
from dc_mail.main import _status_outcome
from dc_mail.status_client import StatusReporter
from route_helpers import (
    BODY,
    SEND,
    STATUS_PATH,
    FakeIdentity,
    FakeSmtp,
    auth,
    install_fake_smtp,
    make_app,
    pem,
    stored_smtp,
)
from structlog.testing import capture_logs

pytestmark = pytest.mark.unit

type Client = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Sink:
    """A status route that records every post, and can fail or wait."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, str]]] = []
        self.status = 204
        self.raises: Exception | None = None
        self.gate: asyncio.Event | None = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.gate is not None:
            await self.gate.wait()
        if self.raises is not None:
            raise self.raises
        self.posts.append((request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(self.status)


def _reporter(
    sink: _Sink, clock: _Clock | None = None, **kwargs: int | float
) -> tuple[StatusReporter, _Clock]:
    clock = clock or _Clock()
    http = httpx.AsyncClient(transport=httpx.MockTransport(sink))
    return StatusReporter("http://identity.test", http, clock=clock, **kwargs), clock


def _started() -> tuple[StatusReporter, _Sink, _Clock]:
    """A running reporter (call from inside a test: the task belongs to the test's loop)."""
    sink = _Sink()
    reporter, clock = _reporter(sink)
    reporter.start()
    return reporter, sink, clock


async def test_a_report_posts_the_outcome_with_the_callers_bearer() -> None:
    reporter, sink, _ = _started()
    reporter.report("caller-token", "accepted")
    await reporter.join()
    await reporter.stop()
    assert sink.posts == [("Bearer caller-token", {"outcome": "accepted"})]


async def test_three_accepted_sends_within_a_minute_post_once_and_a_later_one_posts_again() -> None:
    reporter, sink, clock = _started()
    for moment in (0.0, 10.0, 59.0):
        clock.now = moment
        reporter.report("t", "accepted")
    await reporter.join()
    assert len(sink.posts) == 1
    clock.now = 60.0
    reporter.report("t", "accepted")
    await reporter.join()
    assert len(sink.posts) == 2
    await reporter.stop()


async def test_a_changed_outcome_is_reported_at_once() -> None:
    reporter, sink, _ = _started()
    reporter.report("t", "accepted")
    reporter.report("t", "credentials-rejected")
    reporter.report("t", "credentials-rejected")
    reporter.report("t", "accepted")
    await reporter.join()
    await reporter.stop()
    assert [body["outcome"] for _, body in sink.posts] == [
        "accepted",
        "credentials-rejected",
        "accepted",
    ]


async def test_a_failing_status_route_changes_nothing_and_is_logged_by_class_only() -> None:
    reporter, sink, clock = _started()
    sink.raises = httpx.ConnectError("secret-host.internal refused")
    with capture_logs() as logs:
        reporter.report("bearer-canary", "accepted")
        await reporter.join()
        sink.raises = None
        sink.status = 503
        clock.now = 100.0
        reporter.report("bearer-canary", "accepted")
        await reporter.join()
    await reporter.stop()
    reasons = [e["reason"] for e in logs if e["event"] == "mail_status_failed"]
    assert reasons == ["ConnectError", "status-503"]
    assert "secret-host" not in repr(logs)
    assert "bearer-canary" not in repr(logs)


async def test_report_returns_at_once_while_the_route_is_slow() -> None:
    sink = _Sink()
    sink.gate = asyncio.Event()
    reporter, _ = _reporter(sink)
    reporter.start()
    assert reporter.report("t", "accepted") is None  # a plain call, not awaited
    await asyncio.sleep(0)
    assert sink.posts == []  # still waiting on the route
    sink.gate.set()
    await reporter.join()
    await reporter.stop()
    assert len(sink.posts) == 1


async def test_a_full_queue_drops_the_report_and_counts_it() -> None:
    sink = _Sink()
    reporter, clock = _reporter(sink, queue_size=1)  # not started: nothing drains the queue
    with capture_logs() as logs:
        reporter.report("t", "accepted")
        reporter.report("t", "credentials-rejected")
    assert reporter.dropped == 1
    dropped = [e for e in logs if e["event"] == "mail_status_dropped"]
    assert [(e["reason"], e["dropped"]) for e in dropped] == [("queue-full", 1)]
    # The dropped outcome did not count as reported: the same outcome is not throttled later.
    clock.now = 1.0
    reporter.start()
    await reporter.join()
    reporter.report("t", "credentials-rejected")
    await reporter.join()
    await reporter.stop()
    assert [body["outcome"] for _, body in sink.posts] == ["accepted", "credentials-rejected"]


async def test_start_twice_and_stop_without_start_are_harmless() -> None:
    sink = _Sink()
    reporter, _ = _reporter(sink)
    await reporter.stop()
    reporter.start()
    reporter.start()
    await reporter.stop()
    await reporter.stop()


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (MailSendOut(accepted=2, refused=0), "accepted"),
        (MailSendOut(accepted=1, refused=1, deferred=1), "accepted"),
        (MailSendOut(accepted=0, refused=2, deferred=2), "recipient-deferred"),
        (MailSendOut(accepted=0, refused=2, deferred=1), "recipient-refused"),
        (MailSendOut(accepted=0, refused=2), "recipient-refused"),
    ],
)
def test_the_outcome_reported_for_a_send_that_reached_the_server(
    result: MailSendOut, expected: MailOutcome
) -> None:
    assert _status_outcome(result) == expected


# --- through the route -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def mail_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


@pytest.fixture
def key_dir(tmp_path: Path, mail_key: rsa.RSAPrivateKey) -> Path:
    directory = tmp_path / "keys"
    directory.mkdir()
    (directory / "mail_secret_private.pem").write_bytes(pem(mail_key))
    return directory


def _posts(identity: FakeIdentity) -> list[tuple[str, str]]:
    return [(bearer, json.loads(body)["outcome"]) for bearer, body in identity.status_posts]


async def test_a_send_reports_its_outcome_to_identity_with_the_callers_bearer(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_smtp(monkeypatch)
    identity = FakeIdentity(stored_smtp(mail_key, "pw-1"))
    app = make_app(fake_issuer, identity.client(), key_dir)
    headers = auth(fake_issuer)
    async with asgi_client(app) as client:
        ok = await client.post(SEND, json=BODY, headers=headers)
        monkeypatch.setattr(FakeSmtp, "refuse_passwords", frozenset({"pw-1"}))
        failed = await client.post(SEND, json=BODY, headers=headers)
        await app.state.status_reporter.join()
    assert ok.status_code == 200
    assert failed.status_code == 503
    assert _posts(identity) == [
        (headers["Authorization"], "accepted"),
        (headers["Authorization"], "credentials-rejected"),
    ]
    assert STATUS_PATH == "/internal/v1/settings/mail/status"


async def test_a_refused_config_is_reported_as_config_unavailable(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_smtp(monkeypatch)
    identity = FakeIdentity(stored_smtp(mail_key, "pw-1"))
    identity.config_status = 409
    app = make_app(fake_issuer, identity.client(), key_dir)
    async with asgi_client(app) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
        await app.state.status_reporter.join()
    assert response.status_code == 503
    assert [outcome for _, outcome in _posts(identity)] == ["config-unavailable"]


async def test_a_failing_status_route_does_not_change_the_answer_of_a_send(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_smtp(monkeypatch)
    identity = FakeIdentity(stored_smtp(mail_key, "pw-1"))
    identity.status_handler = lambda request: httpx.Response(500)
    app = make_app(fake_issuer, identity.client(), key_dir)
    async with asgi_client(app) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
        await app.state.status_reporter.join()
    assert response.status_code == 200
    assert response.json() == {"accepted": 1, "refused": 0, "deferred": 0}
    assert len(identity.status_posts) == 1


async def test_helm_and_mailpit_sends_report_too(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_smtp(monkeypatch)
    identity = FakeIdentity({"revision": 0, "provider": None})
    app = make_app(
        fake_issuer,
        identity.client(),
        key_dir,
        smtp_host="mailpit",
        smtp_tls="none",
        mail_mailpit_evaluation=True,
    )
    async with asgi_client(app) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
        await app.state.status_reporter.join()
    assert response.status_code == 200
    assert [outcome for _, outcome in _posts(identity)] == ["accepted"]
    assert identity.config_requests == []
