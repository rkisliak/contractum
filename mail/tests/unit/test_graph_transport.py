"""The Graph sendMail transport: body, sender, safe retries and closed failure codes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest
import respx
import structlog
from dc_core.mail import MailGraphConfig, MailSendOut
from dc_mail import graph
from dc_mail.graph import GraphTransport, classify_graph
from dc_mail.settings import MailSettings
from dc_mail.transport import DeliveryFailed, MailMessage

pytestmark = pytest.mark.unit

TENANT = "11111111-1111-4111-8111-111111111111"
CLIENT = "22222222-2222-4222-8222-222222222222"
SECRET = "client-secret-canary-7f3a"  # noqa: S105 - a test value
MAILBOX = "no-reply@example.test"
TOKEN_URL = f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
SEND_URL = "https://graph.microsoft.com/v1.0/users/no-reply%40example.test/sendMail"
TARGET = MailGraphConfig(tenant_id=TENANT, client_id=CLIENT, mailbox=MAILBOX)


def _message(
    to: tuple[str, ...] = ("a@example.test",),
    *,
    subject: str = "Subject",
    text: str = "Body",
    from_name: str | None = "Contractum",
) -> MailMessage:
    return MailMessage(to, subject, text, from_name, "caller-chosen@evil.test")


class _Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


@pytest.fixture
def sleeps() -> _Sleeps:
    return _Sleeps()


def _transport(http: httpx.AsyncClient, sleeps: _Sleeps) -> GraphTransport:
    return GraphTransport(MailSettings(), http, sleep=sleeps)


def _token(router: respx.MockRouter, *tokens: str) -> respx.Route:
    return router.post(TOKEN_URL).mock(
        side_effect=[
            httpx.Response(200, json={"access_token": t, "expires_in": 3600}) for t in tokens
        ]
    )


async def test_a_202_sends_one_message_as_the_configured_mailbox_and_keeps_a_copy(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(return_value=httpx.Response(202))
        result = await _transport(http, sleeps).send(TARGET, SECRET, _message())
    assert result == MailSendOut(accepted=1, refused=0, deferred=0)
    request = send.calls.last.request
    assert request.headers["authorization"] == "Bearer tok-1"
    assert json.loads(request.content) == {
        "message": {
            "subject": "Subject",
            "body": {"contentType": "Text", "content": "Body"},
            "toRecipients": [{"emailAddress": {"address": "a@example.test"}}],
            "from": {"emailAddress": {"address": MAILBOX, "name": "Contractum"}},
        },
        "saveToSentItems": True,
    }
    assert "caller-chosen" not in request.content.decode()


async def test_the_display_name_is_left_out_when_absent_or_switched_off(
    http: httpx.AsyncClient, sleeps: _Sleeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(return_value=httpx.Response(202))
        transport = _transport(http, sleeps)
        await transport.send(TARGET, SECRET, _message(from_name=None))
        monkeypatch.setattr(graph, "SEND_DISPLAY_NAME", False)
        await transport.send(TARGET, SECRET, _message())
    for call in send.calls:
        assert json.loads(call.request.content)["message"]["from"] == {
            "emailAddress": {"address": MAILBOX}
        }


async def test_the_mailbox_is_quoted_in_the_path(http: httpx.AsyncClient, sleeps: _Sleeps) -> None:
    target = MailGraphConfig(tenant_id=TENANT, client_id=CLIENT, mailbox="a/b?c#d@example.test")
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(url__regex=r"https://graph\.microsoft\.com/.*").mock(
            return_value=httpx.Response(202)
        )
        await _transport(http, sleeps).send(target, SECRET, _message())
    assert send.calls.last.request.url.raw_path == (
        b"/v1.0/users/a%2Fb%3Fc%23d%40example.test/sendMail"
    )


async def test_recipients_keep_the_callers_order_and_twenty_go_in_one_call(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    to = tuple(f"user{n:02d}@example.test" for n in (7, 3, 19, 0, 12, *range(20, 35)))[:20]
    assert len(to) == 20
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(return_value=httpx.Response(202))
        result = await _transport(http, sleeps).send(TARGET, SECRET, _message(to))
    assert send.call_count == 1
    sent = json.loads(send.calls.last.request.content)["message"]["toRecipients"]
    assert [r["emailAddress"]["address"] for r in sent] == list(to)
    assert result == MailSendOut(accepted=20, refused=0, deferred=0)


async def test_non_ascii_text_arrives_unchanged_as_utf8_json(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    subject = "Vertrag überprüft - 契約 - договор"
    text = "Grüße,\nnaïve café ☕ 数据团队\n"
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(return_value=httpx.Response(202))
        await _transport(http, sleeps).send(TARGET, SECRET, _message(subject=subject, text=text))
    body: Any = json.loads(send.calls.last.request.content.decode("utf-8"))
    assert body["message"]["subject"] == subject
    assert body["message"]["body"]["content"] == text
    assert send.calls.last.request.headers["content-type"] == "application/json"


async def test_a_401_then_202_refreshes_the_token_once_and_sends_twice(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router:
        tokens = _token(router, "old", "new")
        send = router.post(SEND_URL).mock(side_effect=[httpx.Response(401), httpx.Response(202)])
        result = await _transport(http, sleeps).send(TARGET, SECRET, _message())
    assert result.accepted == 1
    assert tokens.call_count == 2
    assert [c.request.headers["authorization"] for c in send.calls] == ["Bearer old", "Bearer new"]


async def test_two_401s_are_token_refused_after_one_retry(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router:
        tokens = _token(router, "old", "new")
        send = router.post(SEND_URL).mock(return_value=httpx.Response(401))
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    assert caught.value.code == "graph-token-refused"
    assert send.call_count == 2
    assert tokens.call_count == 2


async def test_a_429_waits_for_retry_after_then_delivers(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(
            side_effect=[httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(202)]
        )
        result = await _transport(http, sleeps).send(TARGET, SECRET, _message())
    assert result.accepted == 1
    assert send.call_count == 2
    assert sleeps.calls == [1.0]


async def test_retry_after_may_be_an_http_date(http: httpx.AsyncClient, sleeps: _Sleeps) -> None:
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=10), usegmt=True)
    with respx.mock() as router:
        _token(router, "tok-1")
        router.post(SEND_URL).mock(
            side_effect=[httpx.Response(429, headers={"Retry-After": when}), httpx.Response(202)]
        )
        await _transport(http, sleeps).send(TARGET, SECRET, _message())
    assert len(sleeps.calls) == 1
    assert 5 < sleeps.calls[0] <= 10


@pytest.mark.parametrize("value", [None, "", "soon", "-3", "Wed, 99 Foo 2026 25:61:61 GMT"])
async def test_a_missing_or_unusable_retry_after_uses_the_default_wait(
    http: httpx.AsyncClient, sleeps: _Sleeps, value: str | None
) -> None:
    headers = {} if value is None else {"Retry-After": value}
    with respx.mock() as router:
        _token(router, "tok-1")
        router.post(SEND_URL).mock(
            side_effect=[httpx.Response(429, headers=headers), httpx.Response(202)]
        )
        await _transport(http, sleeps).send(TARGET, SECRET, _message())
    assert sleeps.calls == [graph.DEFAULT_RETRY_AFTER_S]


async def test_a_past_http_date_waits_zero(http: httpx.AsyncClient, sleeps: _Sleeps) -> None:
    past = "Mon, 01 Jan 2024 00:00:00"  # no zone: read as UTC
    with respx.mock() as router:
        _token(router, "tok-1")
        router.post(SEND_URL).mock(
            side_effect=[httpx.Response(429, headers={"Retry-After": past}), httpx.Response(202)]
        )
        await _transport(http, sleeps).send(TARGET, SECRET, _message())
    assert sleeps.calls == [0.0]


async def test_a_429_asking_for_more_than_the_bound_is_throttled_without_waiting(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(
            return_value=httpx.Response(429, headers={"Retry-After": "3600"})
        )
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    assert caught.value.code == "graph-throttled"
    assert send.call_count == 1
    assert sleeps.calls == []


async def test_repeated_429s_stop_after_the_attempt_bound(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(
            return_value=httpx.Response(429, headers={"Retry-After": "1"})
        )
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    assert caught.value.code == "graph-throttled"
    assert send.call_count == graph.MAX_THROTTLE_SENDS
    assert len(sleeps.calls) == graph.MAX_THROTTLE_SENDS - 1


async def test_total_throttle_wait_is_bounded(http: httpx.AsyncClient, sleeps: _Sleeps) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(
            return_value=httpx.Response(429, headers={"Retry-After": "20"})
        )
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    assert caught.value.code == "graph-throttled"
    assert send.call_count == 2
    assert sleeps.calls == [20.0]


async def test_a_connect_error_is_retried_then_delivers(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(
            side_effect=[httpx.ConnectError("refused"), httpx.Response(202)]
        )
        result = await _transport(http, sleeps).send(TARGET, SECRET, _message())
    assert result.accepted == 1
    assert send.call_count == 2


async def test_a_connection_that_never_starts_gives_up_after_two_retries(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(side_effect=httpx.ConnectTimeout("slow"))
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    assert caught.value.code == "graph-unreachable"
    assert send.call_count == 1 + graph.MAX_CONNECT_RETRIES


@pytest.mark.parametrize(
    "exc", [httpx.ReadTimeout("slow"), httpx.WriteTimeout("slow"), httpx.ReadError("reset")]
)
async def test_a_failure_after_the_request_went_out_is_never_retried(
    http: httpx.AsyncClient, sleeps: _Sleeps, exc: Exception
) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(side_effect=exc)
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    assert caught.value.code == "graph-unreachable"
    assert send.call_count == 1


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (500, "graph-error"),
        (502, "graph-error"),
        (503, "graph-error"),
        (400, "graph-error"),
        (200, "graph-error"),
        (403, "graph-forbidden"),
        (404, "graph-forbidden"),
    ],
)
async def test_other_statuses_are_one_code_and_one_call(
    http: httpx.AsyncClient, sleeps: _Sleeps, status: int, code: str
) -> None:
    with respx.mock() as router:
        _token(router, "tok-1")
        send = router.post(SEND_URL).mock(return_value=httpx.Response(status, text="AADSTS999 x"))
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    assert caught.value.code == code
    assert send.call_count == 1
    assert sleeps.calls == []


async def test_nothing_secret_or_from_the_response_is_raised_or_logged(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router, structlog.testing.capture_logs() as logs:
        _token(router, "tok-secret-canary")
        router.post(SEND_URL).mock(
            return_value=httpx.Response(500, text="AADSTS70000 a@example.test body-canary")
        )
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    shown = repr(caught.value) + str(caught.value) + repr(logs)
    for forbidden in (SECRET, "tok-secret-canary", "AADSTS", "body-canary", "a@example.test"):
        assert forbidden not in shown
    assert logs


async def test_a_token_failure_leaves_through_the_same_closed_codes(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.post(TOKEN_URL).mock(return_value=httpx.Response(401, text="AADSTS7000215"))
        send = router.post(SEND_URL).mock(return_value=httpx.Response(202))
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    assert caught.value.code == "graph-token-refused"
    assert send.call_count == 0


async def test_a_failed_refresh_after_a_401_is_that_failure(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    with respx.mock() as router:
        router.post(TOKEN_URL).mock(
            side_effect=[
                httpx.Response(200, json={"access_token": "old", "expires_in": 3600}),
                httpx.Response(500),
            ]
        )
        router.post(SEND_URL).mock(return_value=httpx.Response(401))
        transport = _transport(http, sleeps)
        message = _message()
        with pytest.raises(DeliveryFailed) as caught:
            await transport.send(TARGET, SECRET, message)
    assert caught.value.code == "graph-unreachable"


async def test_five_concurrent_sends_never_have_more_than_four_requests_in_flight(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    in_flight = 0
    peak = 0
    release = asyncio.Event()

    async def hold(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await release.wait()
        in_flight -= 1
        return httpx.Response(202)

    with respx.mock() as router:
        router.post(TOKEN_URL).mock(
            return_value=httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        )
        router.post(SEND_URL).mock(side_effect=hold)
        transport = _transport(http, sleeps)
        tasks = [asyncio.create_task(transport.send(TARGET, SECRET, _message())) for _ in range(5)]
        for _ in range(20):
            await asyncio.sleep(0)
        assert peak == 4
        release.set()
        results = await asyncio.gather(*tasks)
    assert len(results) == 5
    assert peak == 4


async def test_the_shared_settings_urls_and_timeout_are_used(
    http: httpx.AsyncClient, sleeps: _Sleeps
) -> None:
    settings = MailSettings(
        mail_graph_base_url="http://fake-graph:8080/v1.0",
        mail_graph_token_url_template="http://fake-graph:8080/{tenant_id}/oauth2/v2.0/token",
        mail_graph_timeout_s=3.0,
    )
    with respx.mock() as router:
        router.post(f"http://fake-graph:8080/{TENANT}/oauth2/v2.0/token").mock(
            return_value=httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        )
        send = router.post("http://fake-graph:8080/v1.0/users/no-reply%40example.test/sendMail")
        send.mock(return_value=httpx.Response(202))
        await GraphTransport(settings, http, sleep=sleeps).send(TARGET, SECRET, _message())
    assert send.call_count == 1
    assert send.calls.last.request.extensions["timeout"]["read"] == 3.0


@pytest.mark.parametrize(
    ("result", "stage", "code"),
    [
        (httpx.ConnectError("x"), "send", "graph-unreachable"),
        (httpx.DecodingError("x"), "send", "graph-unreachable"),
        (RuntimeError("x"), "send", "graph-error"),
        (429, "send", "graph-throttled"),
        (429, "token", "graph-throttled"),
        (401, "send", "graph-token-refused"),
        (403, "send", "graph-forbidden"),
        (404, "send", "graph-forbidden"),
        (418, "send", "graph-error"),
        (500, "send", "graph-error"),
        (400, "token", "graph-token-refused"),
        (404, "token", "graph-token-refused"),
        (500, "token", "graph-unreachable"),
        (302, "token", "graph-error"),
    ],
)
def test_classify_graph_is_one_closed_mapping(
    result: int | BaseException, stage: Any, code: str
) -> None:
    assert classify_graph(result, stage=stage) == code
