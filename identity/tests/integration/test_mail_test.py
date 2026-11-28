"""The test email of the Mail settings and the last-send write-back (phase 17).

A Global admin sends one fixed message with the saved setup to their own address and nothing
else: the body has no fields, the address comes from the signed-in account, the result is one value
of a closed set, the last test (outcome, time, who) is stored with one audit event that carries the
outcome only, and the mail service reports its last send through a narrow internal route. The mail
service is a respx stand-in here; what it answers is what the real one answers (see mail's tests).
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from dc_auth.testing import ENTRA_TENANT_ID, FakeIssuer
from dc_core.mail import MAIL_FAILURE_CODES

pytestmark = pytest.mark.integration

TEST = "/api/v1/identity/settings/mail/test"
STATUS = "/internal/v1/settings/mail/status"
ME_EMAIL = "/api/v1/identity/me/email"
MAIL_SEND = "http://mail:8000/internal/v1/mail/send"
ADMIN_EMAIL = "admin@example.com"
FIXED_SUBJECT = "[Contractum] Mail setup test"
PROBLEM = "application/problem+json"
AdminFlow = Callable[[Any, Any], Awaitable[str]]
Sql = Callable[..., list[dict[str, Any]]]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def slug(response: Any) -> str:
    return str(response.json()["type"]).rsplit(":", 1)[-1]


def delivery_failed(code: str) -> httpx.Response:
    return httpx.Response(
        503,
        headers={"content-type": PROBLEM},
        json={
            "type": "urn:dc:problem:mail-delivery-failed",
            "title": "Service Unavailable",
            "status": 503,
            "code": code,
        },
    )


@dataclass
class Rig:
    env: Any
    client: Any
    token: str
    sql: Sql
    mail: respx.Route
    router: respx.MockRouter

    async def post(self, token: str | None = None, **kwargs: Any) -> Any:
        return await self.client.post(TEST, headers=bearer(token or self.token), **kwargs)

    def status(self) -> dict[str, Any]:
        rows = self.sql(self.env.db_url, "SELECT * FROM mail_status")
        return rows[0] if rows else {}

    def events(self) -> list[dict[str, Any]]:
        return self.sql(
            self.env.db_url,
            "SELECT action, aggregate_type, aggregate_id, before, after, scope_path "
            "FROM outbox WHERE action = 'settings.mail_test' ORDER BY id",
        )

    def sent(self) -> list[dict[str, Any]]:
        return [json.loads(call.request.content) for call in self.mail.calls]


@pytest.fixture
async def rig(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    sql: Sql,
) -> AsyncIterator[Rig]:
    with respx.mock(assert_all_called=False) as router:
        route = router.post(MAIL_SEND).mock(
            return_value=httpx.Response(200, json={"accepted": 1, "refused": 0, "deferred": 0})
        )
        env = make_identity()
        async with asgi_client(env.app) as client:
            token = await admin_token(client, env)
            yield Rig(env, client, token, sql, route, router)


async def set_admin_email(rig: Rig, email: str = ADMIN_EMAIL) -> None:
    resp = await rig.client.put(ME_EMAIL, json={"email": email}, headers=bearer(rig.token))
    assert resp.status_code == 200, resp.text


async def test_tracer_an_admin_tests_the_saved_setup_to_their_own_address_only(rig: Rig) -> None:
    await set_admin_email(rig)

    resp = await rig.post(json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["outcome"] == "accepted"
    assert body["sent_to"] == ADMIN_EMAIL
    datetime.fromisoformat(body["tested_at"])
    assert set(body) == {"outcome", "sent_to", "tested_at"}
    # Exactly one request reached mail: the admin's own address, the fixed subject, their bearer.
    assert len(rig.mail.calls) == 1
    request = rig.mail.calls[0].request
    assert request.headers["authorization"] == f"Bearer {rig.token}"
    sent = rig.sent()[0]
    assert sent["to"] == [ADMIN_EMAIL]
    assert sent["subject"] == FIXED_SUBJECT
    assert "accepted" in sent["text"]
    assert "delivered" not in sent["text"].lower()

    status = rig.status()
    assert status["last_test_outcome"] == "accepted"
    assert status["last_test_at"] is not None
    assert status["last_test_by"].startswith("local:")
    assert status["last_send_outcome"] is None  # the last send is mail's own report

    (event,) = rig.events()
    assert event["after"] == {"outcome": "accepted"}
    assert event["before"] is None
    assert event["aggregate_type"] == "platform_settings"
    assert event["aggregate_id"] == "mail"
    assert ADMIN_EMAIL not in json.dumps(event, default=str)


async def test_the_request_can_never_name_a_recipient(rig: Rig) -> None:
    await set_admin_email(rig)
    for payload in (
        {"to": "x@evil.example"},
        {"to": ["x@evil.example"]},
        {"recipient": "x@evil.example"},
        {"cc": "x@evil.example", "subject": "hello"},
    ):
        resp = await rig.post(json=payload)
        assert resp.status_code == 422, payload
        assert "evil.example" not in resp.text
    assert rig.mail.calls.call_count == 0
    assert rig.status() == {}
    assert rig.events() == []
    # An empty request is the whole request, with or without a body.
    assert (await rig.post()).status_code == 200
    assert rig.sent()[0]["to"] == [ADMIN_EMAIL]


async def test_a_local_admin_without_an_email_is_409_before_anything_is_sent(rig: Rig) -> None:
    resp = await rig.post(json={})

    assert resp.status_code == 409, resp.text
    assert slug(resp) == "mail-test-no-address"
    assert rig.mail.calls.call_count == 0
    assert rig.status() == {}
    assert rig.events() == []


async def _entra_admin(rig: Rig, fake_issuer: FakeIssuer, preferred: str) -> str:
    oid = "5b8e0f4a-1c2d-4e3f-9a7b-6c5d4e3f2a1b"
    rig.env.directory.add_principal("user", oid, tenant_id=ENTRA_TENANT_ID)
    rig.sql(
        rig.env.db_url,
        "INSERT INTO entra_registrations (kind, tenant_id, object_id, owner_folder_id,"
        " display_name, is_active, directly_registered, created_by, updated_by)"
        " VALUES ('user', %s, %s, NULL, 'Entra admin', true, true, 'test', 'test')",
        ENTRA_TENANT_ID,
        oid,
    )
    root = rig.sql(rig.env.db_url, "SELECT id FROM folder WHERE kind = 'root'")[0]["id"]
    rig.sql(
        rig.env.db_url,
        "INSERT INTO role_assignments (folder_id, principal_type, principal_id, role,"
        " created_by, updated_by) VALUES (%s, 'user', %s, 'global_admin', 'test', 'test')",
        root,
        f"entra:{ENTRA_TENANT_ID}:{oid}",
    )
    return fake_issuer.mint_entra(oid, preferred_username=preferred)


async def test_an_entra_admin_tests_to_their_sign_in_name_only_when_it_is_an_address(
    rig: Rig, fake_issuer: FakeIssuer
) -> None:
    token = await _entra_admin(rig, fake_issuer, "alice@dev.example")

    resp = await rig.post(token, json={})

    assert resp.status_code == 200, resp.text
    assert resp.json()["sent_to"] == "alice@dev.example"
    assert rig.sent()[0]["to"] == ["alice@dev.example"]
    assert rig.status()["last_test_by"].startswith("entra:")


@pytest.mark.parametrize("preferred", ["alice", "Alice <a@b.example>", "a@b.example\r\nBcc: x@y.z"])
async def test_an_entra_admin_whose_sign_in_name_is_not_an_address_is_409(
    rig: Rig, fake_issuer: FakeIssuer, preferred: str
) -> None:
    token = await _entra_admin(rig, fake_issuer, preferred)

    resp = await rig.post(token, json={})

    assert resp.status_code == 409, resp.text
    assert slug(resp) == "mail-test-address-unusable"
    assert preferred not in resp.text
    assert rig.mail.calls.call_count == 0
    assert rig.events() == []


@pytest.mark.parametrize("code", sorted(MAIL_FAILURE_CODES))
async def test_every_closed_failure_code_is_returned_as_the_outcome(rig: Rig, code: str) -> None:
    await set_admin_email(rig)
    rig.mail.mock(return_value=delivery_failed(code))

    resp = await rig.post(json={})

    assert resp.status_code == 200, resp.text
    assert resp.json()["outcome"] == code
    assert resp.json()["sent_to"] is None
    assert rig.status()["last_test_outcome"] == code
    assert rig.events()[0]["after"] == {"outcome": code}


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (
            httpx.Response(200, json={"accepted": 0, "refused": 1, "deferred": 1}),
            "recipient-deferred",
        ),
        (httpx.Response(200, json={"accepted": 0, "refused": 1}), "recipient-refused"),
        (httpx.Response(200, json={"accepted": 0, "refused": 0}), "mail-unreachable"),
        (httpx.Response(200, text="not json"), "mail-unreachable"),
        (delivery_failed("a-code-nobody-defined"), "mail-unreachable"),
        (delivery_failed("Server says: password hunter2 wrong"), "mail-unreachable"),
        (
            httpx.Response(
                503,
                headers={"content-type": PROBLEM},
                json={"type": "urn:dc:problem:mail-config-unavailable", "status": 503},
            ),
            "config-unavailable",
        ),
        (httpx.Response(503, headers={"content-type": PROBLEM}, json=["x"]), "mail-unreachable"),
        (httpx.Response(503, text="<html>bad gateway</html>"), "mail-unreachable"),
        (httpx.Response(401, json={"detail": "no"}), "mail-unreachable"),
        (httpx.Response(403, json={"detail": "no"}), "mail-unreachable"),
        (httpx.Response(500, text="boom"), "mail-unreachable"),
        (httpx.ConnectError("down"), "mail-unreachable"),
        (httpx.ReadTimeout("slow"), "mail-unreachable"),
    ],
)
async def test_the_mail_answer_is_reduced_to_the_closed_set(
    rig: Rig, answer: Any, outcome: str
) -> None:
    await set_admin_email(rig)
    if isinstance(answer, Exception):
        rig.mail.mock(side_effect=answer)
    else:
        rig.mail.mock(return_value=answer)

    resp = await rig.post(json={})

    assert resp.status_code == 200, resp.text
    assert resp.json()["outcome"] == outcome
    assert resp.json()["sent_to"] is None
    assert "hunter2" not in resp.text
    assert "hunter2" not in json.dumps(rig.events(), default=str)
    assert rig.status()["last_test_outcome"] == outcome


async def test_a_second_test_replaces_the_last_test_and_each_one_is_audited(rig: Rig) -> None:
    await set_admin_email(rig)
    assert (await rig.post(json={})).json()["outcome"] == "accepted"
    rig.mail.mock(return_value=delivery_failed("credentials-rejected"))
    assert (await rig.post(json={})).json()["outcome"] == "credentials-rejected"

    assert rig.status()["last_test_outcome"] == "credentials-rejected"
    assert [e["after"] for e in rig.events()] == [
        {"outcome": "accepted"},
        {"outcome": "credentials-rejected"},
    ]
    assert len(rig.sql(rig.env.db_url, "SELECT 1 FROM mail_status")) == 1


async def test_the_sixth_test_in_ten_minutes_is_429_with_retry_after(rig: Rig) -> None:
    await set_admin_email(rig)
    for _ in range(5):
        assert (await rig.post(json={})).status_code == 200

    limited = await rig.post(json={})

    assert limited.status_code == 429, limited.text
    assert slug(limited) == "too-many-attempts"
    assert 1 <= int(limited.headers["retry-after"]) <= 600
    assert rig.mail.calls.call_count == 5
    assert len(rig.events()) == 5


async def test_nobody_but_a_global_admin_may_test_and_a_pat_is_refused(
    rig: Rig,
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
    grant_sql: Callable[..., None],
    folder_chain: Callable[..., Awaitable[tuple[str, str, str]]],
    create_pat: Callable[..., Awaitable[dict[str, Any]]],
) -> None:
    root = rig.sql(rig.env.db_url, "SELECT id FROM folder WHERE kind = 'root'")[0]["id"]
    org, _project, _team = await folder_chain(rig.client, rig.token, root, "acme")
    reader = await create_user(rig.client, rig.token, "mail-reader")
    grant_sql(rig.env.db_url, reader.principal_id, "global_reader", root)
    org_admin = await create_user(rig.client, rig.token, "mail-org-admin")
    grant_sql(rig.env.db_url, org_admin.principal_id, "org_admin", org)
    nobody = await create_user(rig.client, rig.token, "mail-nobody")
    for user in (reader, org_admin, nobody):
        await rig.client.put(
            ME_EMAIL,
            json={"email": f"{user.username}@example.com"},
            headers=bearer(await login(rig.client, user.username, user.password)),
        )
        token = await login(rig.client, user.username, user.password)
        denied = await rig.post(token, json={})
        assert denied.status_code == 403, user.username

    assert (await rig.client.post(TEST, json={})).status_code == 401

    await set_admin_email(rig)
    pat = (await create_pat(rig.client, rig.token))["token"]
    by_pat = await rig.post(pat, json={})
    assert by_pat.status_code == 403
    assert slug(by_pat) == "interactive-session-required"

    assert rig.mail.calls.call_count == 0
    assert rig.status() == {}
    assert rig.events() == []


# --- the last-send write-back --------------------------------------------------------------------


@dataclass(frozen=True)
class Notifier:
    token: str


@pytest.fixture
async def notifier_rig(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    sql: Sql,
    tmp_path: Path,
) -> AsyncIterator[tuple[Rig, Notifier]]:
    public_id, secret = secrets.token_hex(8), secrets.token_urlsafe(32)
    credential = tmp_path / "notifier_credential"
    credential.write_text(
        f"{public_id}:{hashlib.sha256(secret.encode()).hexdigest()}\n", encoding="utf-8"
    )
    with respx.mock(assert_all_called=False) as router:
        route = router.post(MAIL_SEND)
        env = make_identity(notifier_credential_file=credential)
        async with asgi_client(env.app) as client:
            yield (
                Rig(env, client, await admin_token(client, env), sql, route, router),
                Notifier(f"dcp_{public_id}_{secret}"),
            )


async def report(rig: Rig, token: str, body: Any) -> Any:
    return await rig.client.post(STATUS, json=body, headers=bearer(token))


async def test_the_notifier_reports_the_last_send_and_only_that(
    notifier_rig: tuple[Rig, Notifier],
) -> None:
    rig, notifier = notifier_rig

    resp = await report(rig, notifier.token, {"outcome": "accepted"})

    assert resp.status_code == 204, resp.text
    assert resp.content == b""
    status = rig.status()
    assert status["last_send_outcome"] == "accepted"
    assert status["last_send_at"] is not None
    assert status["last_test_outcome"] is None
    # Status, not a change: nothing is audited for it.
    assert rig.sql(rig.env.db_url, "SELECT 1 FROM outbox WHERE action LIKE 'settings.%%'") == []
    assert (
        rig.sql(rig.env.db_url, "SELECT 1 FROM outbox WHERE aggregate_type = 'platform_settings'")
        == []
    )
    # The narrow permission does not stretch to the test route or to the settings.
    assert (await rig.post(notifier.token, json={})).status_code == 403
    settings = await rig.client.get("/api/v1/identity/settings", headers=bearer(notifier.token))
    assert settings.status_code == 403


async def test_a_global_admin_may_report_too_and_a_reader_may_not(
    notifier_rig: tuple[Rig, Notifier],
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
    grant_sql: Callable[..., None],
) -> None:
    rig, _notifier = notifier_rig
    root = rig.sql(rig.env.db_url, "SELECT id FROM folder WHERE kind = 'root'")[0]["id"]
    reader = await create_user(rig.client, rig.token, "status-reader")
    grant_sql(rig.env.db_url, reader.principal_id, "global_reader", root)
    reader_token = await login(rig.client, reader.username, reader.password)

    denied = await report(rig, reader_token, {"outcome": "accepted"})
    assert denied.status_code == 403, denied.text
    assert rig.status() == {}
    assert (await rig.client.post(STATUS, json={"outcome": "accepted"})).status_code == 401

    allowed = await report(rig, rig.token, {"outcome": "tls-failed"})
    assert allowed.status_code == 204, allowed.text
    assert rig.status()["last_send_outcome"] == "tls-failed"


@pytest.mark.parametrize(
    "body",
    [
        {"outcome": "delivered"},
        {"outcome": "mail-unreachable"},
        {"outcome": "Accepted"},
        {"outcome": "accepted", "address": "x@evil.example"},
        {"outcome": 7},
        {},
        [],
    ],
)
async def test_an_unknown_outcome_or_an_extra_field_is_422_and_writes_nothing(
    notifier_rig: tuple[Rig, Notifier], body: Any
) -> None:
    rig, notifier = notifier_rig

    resp = await report(rig, notifier.token, body)

    assert resp.status_code == 422, resp.text
    assert "evil.example" not in resp.text
    assert rig.status() == {}


async def test_the_same_outcome_within_a_minute_writes_once_and_a_new_one_at_once(
    notifier_rig: tuple[Rig, Notifier],
) -> None:
    rig, notifier = notifier_rig
    throttle = rig.env.app.state.mail_send_status_throttle
    now = [100.0]
    throttle._clock = lambda: now[0]  # noqa: SLF001 - a test clock

    assert (await report(rig, notifier.token, {"outcome": "accepted"})).status_code == 204
    first = rig.status()["last_send_at"]
    now[0] += 30.0
    assert (await report(rig, notifier.token, {"outcome": "accepted"})).status_code == 204
    assert rig.status()["last_send_at"] == first  # a repeat inside the minute is not written

    now[0] += 1.0
    assert (await report(rig, notifier.token, {"outcome": "connection-failed"})).status_code == 204
    assert rig.status()["last_send_outcome"] == "connection-failed"  # a change is written at once

    now[0] += 61.0
    assert (await report(rig, notifier.token, {"outcome": "connection-failed"})).status_code == 204
    assert rig.status()["last_send_at"] >= first
    assert len(rig.sql(rig.env.db_url, "SELECT 1 FROM mail_status")) == 1


async def test_a_test_and_a_send_report_share_one_row_without_overwriting_each_other(
    notifier_rig: tuple[Rig, Notifier],
) -> None:
    rig, notifier = notifier_rig
    rig.mail.mock(return_value=httpx.Response(200, json={"accepted": 1, "refused": 0}))
    await set_admin_email(rig)

    assert (await rig.post(json={})).json()["outcome"] == "accepted"
    assert (await report(rig, notifier.token, {"outcome": "server-busy"})).status_code == 204

    status = rig.status()
    assert (status["last_test_outcome"], status["last_send_outcome"]) == ("accepted", "server-busy")
    assert status["last_test_by"] is not None


async def test_the_mail_tab_state_shows_the_last_test_and_the_last_send(
    notifier_rig: tuple[Rig, Notifier],
) -> None:
    rig, notifier = notifier_rig
    rig.mail.mock(return_value=delivery_failed("tls-required"))
    await set_admin_email(rig)
    await rig.post(json={})
    await report(rig, notifier.token, {"outcome": "recipient-refused"})
    # The settings list asks every service's About; none answers here.
    rig.router.get(url__regex=r"http://[a-z]+:8000/internal/v1/about").mock(
        side_effect=httpx.ConnectError("down")
    )

    listed = await rig.client.get("/api/v1/identity/settings", headers=bearer(rig.token))

    assert listed.status_code == 200, listed.text
    section = next(s for s in listed.json()["sections"] if s["section"] == "mail")
    state = section["mail"]
    assert state["last_test"]["outcome"] == "tls-required"
    assert state["last_send"]["outcome"] == "recipient-refused"
    assert ADMIN_EMAIL not in listed.text
