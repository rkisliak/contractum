"""Phase 17 tracer end to end: an admin's saved mail setup carries the very next send.

A local Global admin saves an SMTP setup for ``mailpit-auth`` (STARTTLS on 2525, a login the server
checks exactly, a certificate the dev CA signed) with their own password. The very next
``POST /internal/v1/mail/send`` is delivered through that server with that password, with no
restart of any service. Deleting the setup returns the next send to the default Mailpit.

The save goes through the gateway like a browser; the send and the ETag read go straight to the
services on the backend network (like the other e2e tests), with the admin's bearer, because a
Global admin holds ``mail:send``. Every test restores the default in ``finally``, so the journey
is re-runnable on a warm stack.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

if TYPE_CHECKING:
    from conftest import Mailpit

pytestmark = pytest.mark.e2e

MAIL_SETTINGS = "/api/v1/identity/settings/mail"
MAIL_CONFIG = "/internal/v1/settings/mail"
MAIL_SEND = "/internal/v1/mail/send"
SECRETS = Path("/run/secrets")
CATCHER_HOST = "mailpit-auth"
CATCHER_PORT = 2525
CATCHER_USER = "e2e-mail"
DELIVERY_WAIT_S = 20.0

Headers = dict[str, str]


def _bearer(token: str) -> Headers:
    return {"Authorization": f"Bearer {token}"}


def _login_password() -> str:
    """The catcher's password, from the e2e secrets (never from the environment or the code)."""
    return (SECRETS / "mailpit_auth_password").read_text(encoding="utf-8").strip()


async def _current_etag(internal: Callable[[str], httpx.AsyncClient], token: str) -> str:
    response = await internal("identity").get(MAIL_CONFIG, headers=_bearer(token))
    assert response.status_code == 200, response.text
    return str(response.headers["ETag"])


async def _save(
    gateway: httpx.AsyncClient,
    internal: Callable[[str], httpx.AsyncClient],
    token: str,
    admin_password: str,
    smtp_password: str,
) -> httpx.Response:
    body: dict[str, Any] = {
        "values": {
            "provider": "smtp",
            "smtp": {
                "host": CATCHER_HOST,
                "port": CATCHER_PORT,
                "tls": "starttls",
                "username": CATCHER_USER,
            },
        },
        "secrets": {"smtp_password": smtp_password},
        "current_password": admin_password,
    }
    return await gateway.put(
        MAIL_SETTINGS,
        json=body,
        headers={**_bearer(token), "If-Match": await _current_etag(internal, token)},
    )


async def _reset(
    gateway: httpx.AsyncClient, internal: Callable[[str], httpx.AsyncClient], token: str
) -> None:
    response = await gateway.delete(
        MAIL_SETTINGS,
        headers={**_bearer(token), "If-Match": await _current_etag(internal, token)},
    )
    assert response.status_code == 200, response.text


async def _send(
    internal: Callable[[str], httpx.AsyncClient], token: str, subject: str, recipient: str
) -> httpx.Response:
    return await internal("mail").post(
        MAIL_SEND,
        json={"to": [recipient], "subject": subject, "text": "Sent by the Phase 17 e2e journey."},
        headers=_bearer(token),
    )


async def test_the_saved_setup_carries_the_next_send_and_reset_restores_the_default(
    gateway: httpx.AsyncClient,
    internal: Callable[[str], httpx.AsyncClient],
    admin_token: str,
    admin_password: str,
    mailpit: Mailpit,
    mailpit_auth: Mailpit,
    wait_for: Callable[..., Any],
) -> None:
    run = uuid.uuid4().hex[:12]
    recipient = f"tracer-{run}@example.test"
    stored_subject = f"Stored{run}"
    default_subject = f"Default{run}"
    try:
        saved = await _save(gateway, internal, admin_token, admin_password, _login_password())
        assert saved.status_code == 200, saved.text
        assert saved.json()["secrets"] == {"smtp_password": True, "graph_client_secret": False}

        sent = await _send(internal, admin_token, stored_subject, recipient)
        assert sent.status_code == 200, sent.text
        assert sent.json()["accepted"] == 1
        assert sent.json()["refused"] == 0

        found = await wait_for(
            lambda: mailpit_auth.search(f"subject:{stored_subject}"),
            DELIVERY_WAIT_S,
            description="the message at the TLS and password server",
        )
        assert len(found) == 1
        # Nothing went to the default catcher: the stored setup replaced it.
        assert await mailpit.search(f"subject:{stored_subject}") == []
    finally:
        await _reset(gateway, internal, admin_token)

    # No restart of any service: the next send reads the cleared setup and uses the default.
    back = await _send(internal, admin_token, default_subject, recipient)
    assert back.status_code == 200, back.text
    found_default = await wait_for(
        lambda: mailpit.search(f"subject:{default_subject}"),
        DELIVERY_WAIT_S,
        description="the message at the default catcher",
    )
    assert len(found_default) == 1
    assert await mailpit_auth.search(f"subject:{default_subject}") == []


async def test_a_wrong_password_is_a_real_rejection_and_never_falls_back_to_the_default(
    gateway: httpx.AsyncClient,
    internal: Callable[[str], httpx.AsyncClient],
    admin_token: str,
    admin_password: str,
    mailpit: Mailpit,
    mailpit_auth: Mailpit,
) -> None:
    run = uuid.uuid4().hex[:12]
    subject = f"Refused{run}"
    try:
        saved = await _save(gateway, internal, admin_token, admin_password, f"wrong-{run}")
        assert saved.status_code == 200, saved.text

        sent = await _send(internal, admin_token, subject, f"tracer-{run}@example.test")
        assert sent.status_code == 503, sent.text
        problem = sent.json()
        assert problem["type"] == "urn:dc:problem:mail-delivery-failed"
        assert problem["code"] == "credentials-rejected"
        assert await mailpit_auth.search(f"subject:{subject}") == []
        assert await mailpit.search(f"subject:{subject}") == []
    finally:
        await _reset(gateway, internal, admin_token)
