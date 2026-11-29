"""``send_email``: a message the mail service would refuse is never sent; failures are codes."""

from __future__ import annotations

import json

import httpx
import pytest
from dc_contracts.api.settings import _outcome
from dc_contracts.mailer import EmailOutcome, send_email
from dc_contracts.settings import ContractsSettings
from dc_core.mail import MAIL_FAILURE_CODES
from pydantic import SecretStr

pytestmark = pytest.mark.unit

KEY = "dcp_testkey_notifier-secret-value"  # noqa: S105 - a test token, not a secret


def _settings() -> ContractsSettings:
    return ContractsSettings(
        database_url="postgresql+psycopg://nobody:nobody@127.0.0.1:1/never",  # type: ignore[arg-type]
        mail_url="http://mail:8000",
        mail_api_key=SecretStr(KEY),
    )


async def _send(handler: httpx.MockTransport, recipients: list[str]) -> EmailOutcome:
    async with httpx.AsyncClient(transport=handler) as client:
        return await send_email(client, _settings(), recipients, "subject", "text")


async def test_a_recipient_the_mail_service_would_refuse_is_never_sent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"refused": []})

    outcome = await _send(httpx.MockTransport(handler), ["not an address"])
    assert outcome == EmailOutcome(False, 0, "mail-invalid-message")
    assert seen == []


async def test_a_mail_service_that_does_not_answer_in_time_is_a_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    outcome = await _send(httpx.MockTransport(handler), ["a@example.test"])
    assert outcome == EmailOutcome(False, 0, "mail-timeout")


PROBLEM = "application/problem+json"
DELIVERY_FAILED = "urn:dc:problem:mail-delivery-failed"
CONFIG_UNAVAILABLE = "urn:dc:problem:mail-config-unavailable"


def _answer(status: int, body: bytes, media_type: str = PROBLEM) -> httpx.MockTransport:
    return httpx.MockTransport(
        lambda request: httpx.Response(status, content=body, headers={"Content-Type": media_type})
    )


def _problem(type_: str, **extra: object) -> bytes:
    return json.dumps(
        {"type": type_, "title": "Service Unavailable", "status": 503, **extra}
    ).encode()


@pytest.mark.parametrize("code", sorted(MAIL_FAILURE_CODES))
async def test_every_closed_failure_code_of_the_mail_service_is_read(code: str) -> None:
    transport = _answer(503, _problem(DELIVERY_FAILED, code=code))
    outcome = await _send(transport, ["a@example.test"])
    assert outcome == EmailOutcome(False, 0, f"mail-{code}", status=503)


@pytest.mark.parametrize(
    "code",
    ["anything-else", "accepted", "", 7, None, ["connection-failed"], "tls-failed\r\nX: y"],
)
async def test_a_code_outside_the_closed_set_is_never_trusted(code: object) -> None:
    transport = _answer(503, _problem(DELIVERY_FAILED, code=code))
    outcome = await _send(transport, ["a@example.test"])
    assert outcome == EmailOutcome(False, 0, "mail-http-503", status=503)


async def test_a_delivery_problem_without_a_code_stays_http_503() -> None:
    outcome = await _send(_answer(503, _problem(DELIVERY_FAILED)), ["a@example.test"])
    assert outcome == EmailOutcome(False, 0, "mail-http-503", status=503)


async def test_a_missing_mail_setup_is_its_own_code() -> None:
    outcome = await _send(_answer(503, _problem(CONFIG_UNAVAILABLE)), ["a@example.test"])
    assert outcome == EmailOutcome(False, 0, "mail-config-unavailable", status=503)


@pytest.mark.parametrize(
    ("body", "media_type"),
    [
        (b"<html>gateway down</html>", PROBLEM),
        (b"not json", "application/json"),
        (b"[1, 2]", PROBLEM),
        (b'{"type": 5, "code": "tls-failed"}', PROBLEM),
        (b'{"type": "urn:dc:problem:other", "code": "tls-failed"}', PROBLEM),
        (_problem(DELIVERY_FAILED, code="tls-failed"), "application/json"),
        (_problem(DELIVERY_FAILED, code="tls-failed"), "text/plain"),
        (b"[" * 100_000, PROBLEM),
        (b"\xff\xfe", PROBLEM),
        (b"", PROBLEM),
    ],
)
async def test_an_answer_that_is_not_the_mail_problem_stays_http_503(
    body: bytes, media_type: str
) -> None:
    outcome = await _send(_answer(503, body, media_type), ["a@example.test"])
    assert outcome == EmailOutcome(False, 0, "mail-http-503", status=503)


async def test_the_problem_body_is_read_for_503_only() -> None:
    body = _problem(DELIVERY_FAILED, code="tls-failed")
    outcome = await _send(_answer(502, body), ["a@example.test"])
    assert outcome == EmailOutcome(False, 0, "mail-http-502", status=502)


async def test_a_media_type_parameter_does_not_hide_the_problem() -> None:
    body = _problem(DELIVERY_FAILED, code="graph-throttled")
    outcome = await _send(
        _answer(503, body, "application/problem+json; charset=utf-8"), ["a@example.test"]
    )
    assert outcome == EmailOutcome(False, 0, "mail-graph-throttled", status=503)


@pytest.mark.parametrize(
    ("error", "status", "outcome"),
    [
        ("mail-not-configured", None, "not-configured"),
        ("mail-smtp-not-configured", 503, "not-configured"),
        ("mail-recipients-refused", 200, "refused"),
        ("mail-recipient-refused", 503, "refused"),
        ("mail-invalid-message", None, "refused"),
        ("mail-http-403", 403, "refused"),
        ("mail-credentials-rejected", 503, "unavailable"),
        ("mail-recipient-deferred", 503, "unavailable"),
        ("mail-config-unavailable", 503, "unavailable"),
        ("mail-http-503", 503, "unavailable"),
        ("mail-timeout", None, "unavailable"),
    ],
)
def test_the_test_email_outcome_follows_the_failure_code(
    error: str, status: int | None, outcome: str
) -> None:
    result = EmailOutcome(False, 0, error, status=status)
    assert _outcome(result) == outcome


def test_a_sent_message_is_sent() -> None:
    assert _outcome(EmailOutcome(True, 0, None, status=200)) == "sent"
