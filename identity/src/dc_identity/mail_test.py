"""The test email of the Mail settings and the last-send status that the mail service reports.

A Global admin tests the saved setup by sending one fixed message to their own address, and to
nothing else: the address is resolved here, from the acting principal (a local user's stored email,
or an Entra user's sign-in name when it is an email address), never from the request. The request
body has no fields. The mail service answers with a send result; this module reduces it to one
value of a closed set (a ``MailOutcome`` code, or ``mail-unreachable`` when the mail service itself
cannot be asked) and nothing else leaves: no server text, no reply, no address (the admin's own
address is returned only when the message was accepted).

"Accepted" means the SMTP server or Graph took the message, which says nothing about the inbox.

``MailTestLimiter`` keeps the per-principal and per-process windows. The last test (outcome, time
and who) goes into ``mail_status`` in the same unit of work as the one ``settings.mail_test`` audit
event, which carries the outcome only. The last send is written by the mail service through the
internal status route (``SendStatusThrottle`` keeps one process from rewriting the same outcome
more than once a minute); it is status, not a change, so it is not audited.
"""

from __future__ import annotations

import json
import math
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Final, Literal, get_args

import httpx
import structlog
from dc_auth.principal import Principal
from dc_core.http import make_client
from dc_core.mail import MAIL_FAILURE_CODES, MAIL_SEND_PATH, MailOutcome, MailSendIn, MailSendOut
from dc_core.problems import PROBLEM_MEDIA_TYPE, ProblemError, problem_type
from dc_core.uow import UnitOfWork
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from dc_identity.models import MailStatus, User
from dc_identity.principal_ids import ENTRA_PREFIX, parse_principal_id
from dc_identity.sessions import root_folder_id
from dc_identity.settings import IdentitySettings

_log = structlog.get_logger("dc_identity")

MAIL_TEST_SUBJECT: Final = "[Contractum] Mail setup test"
MAIL_TEST_BODY: Final = (
    "This message was sent from the mail settings of Contractum to check the saved mail setup.\n"
    "\n"
    "The mail server accepted it. If you did not expect it, you can ignore it; no action is needed."
)

PER_PRINCIPAL_LIMIT, PER_PRINCIPAL_WINDOW_S = 5, 600.0
PER_PROCESS_LIMIT, PER_PROCESS_WINDOW_S = 30, 3600.0
SEND_STATUS_THROTTLE_S: Final = 60.0

_PROBLEM_READ_LIMIT: Final = 8192
_CONFIG_UNAVAILABLE: Final = "config-unavailable"
_UNREACHABLE: Final = "mail-unreachable"

MailTestOutcome = MailOutcome | Literal["mail-unreachable"]
_RECORDABLE: Final[frozenset[str]] = frozenset(get_args(MailOutcome))


class IdentityMailTestIn(BaseModel):
    """The test request has no fields: the recipient is never the caller's to choose."""

    model_config = ConfigDict(extra="forbid")


class IdentityMailTestOut(BaseModel):
    """The result of one test. ``sent_to`` is the admin's own address and only when accepted."""

    outcome: MailTestOutcome
    sent_to: str | None
    tested_at: datetime


class MailTestLimiter:
    """Sliding windows, in process: a per-principal one and a per-process one."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._principals: dict[str, deque[float]] = {}
        self._process: deque[float] = deque()

    @staticmethod
    def _trim(hits: deque[float], now: float, window: float) -> None:
        while hits and now - hits[0] >= window:
            hits.popleft()

    def check(self, principal_id: str) -> int | None:
        """``None`` when allowed (and counted), else the seconds until a slot frees up."""
        now = self._clock()
        own = self._principals.setdefault(principal_id, deque())
        self._trim(own, now, PER_PRINCIPAL_WINDOW_S)
        self._trim(self._process, now, PER_PROCESS_WINDOW_S)
        waits: list[int] = []
        if len(own) >= PER_PRINCIPAL_LIMIT:
            waits.append(math.ceil(PER_PRINCIPAL_WINDOW_S - (now - own[0])))
        if len(self._process) >= PER_PROCESS_LIMIT:
            waits.append(math.ceil(PER_PROCESS_WINDOW_S - (now - self._process[0])))
        if waits:
            return max(1, *waits)
        own.append(now)
        self._process.append(now)
        if len(self._principals) > 1000:  # forget principals with nothing left in the window
            for key, hits in self._principals.copy().items():
                self._trim(hits, now, PER_PRINCIPAL_WINDOW_S)
                if not hits:
                    del self._principals[key]
        return None


class SendStatusThrottle:
    """At most one write per outcome change, or per minute for the same outcome, in this process."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._last: tuple[str, float] | None = None

    def allow(self, outcome: str) -> bool:
        """True when ``outcome`` should be written now (and counts it as written)."""
        now = self._clock()
        last = self._last
        if last is not None and last[0] == outcome and now - last[1] < SEND_STATUS_THROTTLE_S:
            return False
        self._last = (outcome, now)
        return True


def _valid_destination(address: str) -> str | None:
    """``address`` when the mail service would accept it as a recipient, else ``None``."""
    try:
        return MailSendIn(to=[address], subject=MAIL_TEST_SUBJECT, text=MAIL_TEST_BODY).to[0]
    except ValidationError:
        return None


def _refused(slug: str, detail: str) -> ProblemError:
    return ProblemError(409, slug, "Conflict", detail)


async def resolve_recipient(session: AsyncSession, principal: Principal) -> str:
    """The acting admin's own address, or a 409 before anything is sent.

    A local user's stored email; an Entra user's sign-in name only when it is an email address
    the mail service accepts. The sign-in name is used as a destination, never as authority.
    """
    if principal.id.startswith(ENTRA_PREFIX):
        hint = principal.username_hint
        found = _valid_destination(hint) if hint else None
        if found is None:
            raise _refused(
                "mail-test-address-unusable",
                "Your sign-in name is not an email address, so there is nowhere to send a test.",
            )
        return found
    ref = parse_principal_id(principal.id)
    if ref is None or ref.kind != "local_user":
        raise _refused(
            "mail-test-address-unusable",
            "This account has no address a test email can be sent to.",
        )
    email = (
        await session.execute(select(User.email).where(User.id == ref.local_id))
    ).scalar_one_or_none()
    if not email:
        raise _refused(
            "mail-test-no-address",
            "Add your email to your profile first; the test is sent to your own address only.",
        )
    found = _valid_destination(email)
    if found is None:
        raise _refused(
            "mail-test-address-unusable",
            "The email in your profile cannot be used for a test email.",
        )
    return found


def _problem_outcome(response: httpx.Response) -> str:
    """The outcome of a non-200 answer: only a 503 problem of the two mail types is read, and a
    delivery code only from the closed set; anything else is ``mail-unreachable``."""
    if response.status_code != 503:
        return _UNREACHABLE
    media_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != PROBLEM_MEDIA_TYPE or len(response.content) > _PROBLEM_READ_LIMIT:
        return _UNREACHABLE
    try:
        problem: Any = json.loads(response.content)
    except ValueError:
        return _UNREACHABLE
    if not isinstance(problem, dict):
        return _UNREACHABLE
    kind = problem.get("type")
    if kind == problem_type("mail-config-unavailable"):
        return _CONFIG_UNAVAILABLE
    code = problem.get("code")
    if (
        kind == problem_type("mail-delivery-failed")
        and isinstance(code, str)
        and code in MAIL_FAILURE_CODES
    ):
        return code
    return _UNREACHABLE


def _answer_outcome(response: httpx.Response) -> str:
    if response.status_code != 200:
        return _problem_outcome(response)
    try:
        answer = MailSendOut.model_validate_json(response.content)
    except ValidationError:
        return _UNREACHABLE
    if answer.deferred > 0:
        return "recipient-deferred"
    if answer.accepted < 1:
        return "recipient-refused" if answer.refused > 0 else _UNREACHABLE
    return "accepted"


async def ask_mail_service(settings: IdentitySettings, bearer: str, recipient: str) -> str:
    """Send the fixed test message to ``recipient`` and return the outcome (never raises)."""
    content = MailSendIn(
        to=[recipient], subject=MAIL_TEST_SUBJECT, text=MAIL_TEST_BODY
    ).model_dump_json()
    try:
        async with make_client(timeout_s=settings.mail_test_timeout_s) as http:
            response = await http.post(
                settings.mail_url.rstrip("/") + MAIL_SEND_PATH,
                content=content,
                headers={"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"},
            )
    except httpx.HTTPError:
        return _UNREACHABLE
    return _answer_outcome(response)


async def _status_row(uow: UnitOfWork) -> MailStatus:
    """The one ``mail_status`` row, created on first use, locked for this transaction."""
    session = uow.session
    await session.execute(
        pg_insert(MailStatus)
        .values(id=1, created_by=uow.actor.id, updated_by=uow.actor.id)
        .on_conflict_do_nothing(index_elements=[MailStatus.id])
    )
    return (
        await session.execute(select(MailStatus).where(MailStatus.id == 1).with_for_update())
    ).scalar_one()


async def run_mail_test(
    uow: UnitOfWork,
    settings: IdentitySettings,
    principal: Principal,
    bearer: str,
    recipient: str,
) -> IdentityMailTestOut:
    """Ask the mail service to send the test to ``recipient`` and record the result.

    The mail call is made before the transaction does any work, so a slow mail server never holds
    a database lock. The unit of work records the last test and one audit event (outcome only).
    """
    outcome = await ask_mail_service(settings, bearer, recipient)
    tested_at = datetime.now(UTC)
    status = await _status_row(uow)
    status.last_test_outcome = outcome
    status.last_test_at = tested_at
    status.last_test_by = principal.id
    uow.audit(
        "settings.mail_test",
        "platform_settings",
        "mail",
        before=None,
        after={"outcome": outcome},
        scope_path=[await root_folder_id(uow.session)],
    )
    await uow.commit()
    # The outcome code only: never the address, the server's text or the caller's token.
    _log.info("mail_test", principal_id=principal.id, outcome=outcome)
    return IdentityMailTestOut(
        outcome=outcome,
        sent_to=recipient if outcome == "accepted" else None,
        tested_at=tested_at,
    )


async def record_send_status(uow: UnitOfWork, outcome: str) -> None:
    """Write the last send outcome and the database time. Status, not a change: no audit event."""
    if outcome not in _RECORDABLE:
        raise ValueError("outcome outside the closed set")
    status = await _status_row(uow)
    status.last_send_outcome = outcome
    status.last_send_at = func.now()
    await uow.commit()


__all__ = [
    "MAIL_TEST_BODY",
    "MAIL_TEST_SUBJECT",
    "IdentityMailTestIn",
    "IdentityMailTestOut",
    "MailTestLimiter",
    "MailTestOutcome",
    "SendStatusThrottle",
    "ask_mail_service",
    "record_send_status",
    "resolve_recipient",
    "run_mail_test",
]
