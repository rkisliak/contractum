"""The pure parts of the test email: the two rate windows, the status throttle, the recipient
rules that need no database and the reduction of mail's answer to the closed set."""

from __future__ import annotations

import uuid
from typing import Any, cast

import httpx
import pytest
from dc_auth.principal import Principal
from dc_core.problems import ProblemError
from dc_identity.mail_test import (
    PER_PRINCIPAL_LIMIT,
    PER_PRINCIPAL_WINDOW_S,
    PER_PROCESS_LIMIT,
    PER_PROCESS_WINDOW_S,
    SEND_STATUS_THROTTLE_S,
    MailTestLimiter,
    SendStatusThrottle,
    _answer_outcome,
    record_send_status,
    resolve_recipient,
)

pytestmark = pytest.mark.unit


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def principal(pid: str, hint: str | None = None, ptype: str = "user") -> Principal:
    return Principal(
        id=pid,
        type=ptype,
        display="Someone",
        issuer="https://issuer.example",
        subject="subject",
        via="jwt",
        scopes=frozenset({"api"}),
        username_hint=hint,
    )


class Rows:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one_or_none(self) -> Any:
        return self._value


class StubSession:
    """Answers the one ``select(User.email)`` of the local branch."""

    def __init__(self, value: Any) -> None:
        self.value = value
        self.asked = 0

    async def execute(self, _statement: Any) -> Rows:
        self.asked += 1
        return Rows(self.value)


LOCAL = f"local:{uuid.uuid4()}"


def test_a_principal_is_limited_to_five_tests_in_ten_minutes_and_recovers() -> None:
    clock = Clock()
    limiter = MailTestLimiter(clock)
    for _ in range(PER_PRINCIPAL_LIMIT):
        assert limiter.check(LOCAL) is None
    wait = limiter.check(LOCAL)
    assert wait is not None
    assert 1 <= wait <= PER_PRINCIPAL_WINDOW_S
    assert limiter.check("local:another") is None  # the window is per principal
    clock.now += PER_PRINCIPAL_WINDOW_S
    assert limiter.check(LOCAL) is None


def test_the_process_window_caps_all_admins_together() -> None:
    clock = Clock()
    limiter = MailTestLimiter(clock)
    for index in range(PER_PROCESS_LIMIT):
        assert limiter.check(f"local:{index}") is None
        clock.now += 1.0
    wait = limiter.check("local:another")
    assert wait is not None
    assert 1 <= wait <= PER_PROCESS_WINDOW_S
    clock.now += PER_PROCESS_WINDOW_S
    assert limiter.check("local:another") is None


def test_idle_principals_are_forgotten_once_the_table_grows() -> None:
    clock = Clock()
    limiter = MailTestLimiter(clock)
    for index in range(1001):
        clock.now += 4000.0  # every earlier entry has left both windows
        assert limiter.check(f"local:{index}") is None
    assert len(limiter._principals) < 1001  # noqa: SLF001


def test_the_status_throttle_writes_a_change_at_once_and_a_repeat_once_a_minute() -> None:
    clock = Clock()
    throttle = SendStatusThrottle(clock)
    assert throttle.allow("accepted") is True
    clock.now += SEND_STATUS_THROTTLE_S - 1
    assert throttle.allow("accepted") is False
    assert throttle.allow("tls-failed") is True
    assert throttle.allow("accepted") is True  # a change, even back to an earlier outcome
    clock.now += SEND_STATUS_THROTTLE_S
    assert throttle.allow("accepted") is True


async def test_an_entra_account_without_an_address_shaped_sign_in_name_is_refused() -> None:
    for hint in (None, "", "alice", "a b@example.com", "x@y"):
        stub_session = StubSession(None)
        caller = principal("entra:11111111-2222-4333-8444-555555555555:abc", hint)
        with pytest.raises(ProblemError) as caught:
            await resolve_recipient(
                stub_session,  # type: ignore[arg-type]
                caller,
            )
        assert caught.value.slug == "mail-test-address-unusable"
        assert caught.value.status == 409


async def test_an_entra_sign_in_name_that_is_an_address_is_the_destination() -> None:
    session = StubSession(None)
    found = await resolve_recipient(
        session,  # type: ignore[arg-type]
        principal("entra:11111111-2222-4333-8444-555555555555:abc", "alice@dev.example"),
    )
    assert found == "alice@dev.example"
    assert session.asked == 0  # nothing is read from the database for an Entra account


@pytest.mark.parametrize("pid", ["fake:someone", "sa:" + str(uuid.uuid4()), "local:not-a-guid"])
async def test_an_account_that_is_neither_local_nor_entra_has_no_address(pid: str) -> None:
    session = StubSession("admin@example.com")
    caller = principal(pid, "x@example.com")
    with pytest.raises(ProblemError) as caught:
        await resolve_recipient(session, caller)  # type: ignore[arg-type]
    assert caught.value.slug == "mail-test-address-unusable"
    assert session.asked == 0


async def test_a_local_user_without_an_email_or_with_an_unusable_one() -> None:
    for stored, slug in (
        (None, "mail-test-no-address"),
        ("", "mail-test-no-address"),
        ("not an address", "mail-test-address-unusable"),
    ):
        stub_session = StubSession(stored)
        caller = principal(LOCAL)
        with pytest.raises(ProblemError) as caught:
            await resolve_recipient(stub_session, caller)  # type: ignore[arg-type]
        assert caught.value.slug == slug


async def test_a_local_users_stored_email_is_the_destination() -> None:
    found = await resolve_recipient(
        StubSession("admin@example.com"),  # type: ignore[arg-type]
        principal(LOCAL, "ignored@example.com"),
    )
    assert found == "admin@example.com"  # the sign-in hint is never used for a local user


@pytest.mark.parametrize(
    ("response", "outcome"),
    [
        (httpx.Response(200, json={"accepted": 1, "refused": 0}), "accepted"),
        (httpx.Response(200, json={"accepted": 1, "refused": 0, "deferred": 0}), "accepted"),
        (
            httpx.Response(200, json={"accepted": 0, "refused": 1, "deferred": 1}),
            "recipient-deferred",
        ),
        (httpx.Response(200, json={"accepted": 0, "refused": 1}), "recipient-refused"),
        (httpx.Response(200, json={"accepted": 0, "refused": 0}), "mail-unreachable"),
        (httpx.Response(200, json={"accepted": "many"}), "mail-unreachable"),
        (httpx.Response(204), "mail-unreachable"),
    ],
)
def test_a_successful_answer_is_read_by_its_counts(response: httpx.Response, outcome: str) -> None:
    assert _answer_outcome(response) == outcome


def test_an_oversized_or_mistyped_problem_is_never_read() -> None:
    big = httpx.Response(
        503,
        headers={"content-type": "application/problem+json"},
        content=b'{"type": "urn:dc:problem:mail-delivery-failed", "code": "tls-failed", "pad": "'
        + b"x" * 9000
        + b'"}',
    )
    wrong_type = httpx.Response(
        503,
        headers={"content-type": "text/plain"},
        content=b'{"type": "urn:dc:problem:mail-delivery-failed", "code": "tls-failed"}',
    )
    assert _answer_outcome(big) == "mail-unreachable"
    assert _answer_outcome(wrong_type) == "mail-unreachable"


@pytest.mark.parametrize("content", [b"not json at all", b'["a", "list"]', b'"a string"'])
def test_a_problem_body_that_is_not_a_json_object_is_never_read(content: bytes) -> None:
    unreadable = httpx.Response(
        503, headers={"content-type": "application/problem+json"}, content=content
    )
    assert _answer_outcome(unreadable) == "mail-unreachable"


async def test_an_outcome_outside_the_closed_set_is_never_recorded() -> None:
    with pytest.raises(ValueError, match="closed set"):
        await record_send_status(cast(Any, None), "invented-outcome")
