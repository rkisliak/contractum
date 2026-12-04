"""Phase 17 end to end: an admin's saved mail setup, through the gateway, on the running stack.

The first two tests are the tracer (plan 17-01): a local Global admin saves an SMTP setup for
``mailpit-auth`` (STARTTLS on 2525, a login the server checks exactly, a certificate the dev CA
signed) with their own password, the very next ``POST /internal/v1/mail/send`` is delivered through
that server with that password with no restart of any service, and deleting the setup returns the
next send to the default Mailpit. A wrong stored password is a real rejection, never a fallback.

The journeys of plan 17-13 follow. Each runs as its own temporary local Global admin (a fresh user
with its own password and email, so the real admin's password, email and test-email quota are never
touched; the grant is revoked afterwards) and restores the default in ``finally``:

* ``test_smtp_admin_setup_test_and_notice``: the admin's email, an SMTP save with their own
  password, the test route (accepted, the message in ``mailpit-auth``) and a real subscription
  notice sent by the contracts worker with the notifier key through the same setup; after the reset
  the next notice goes to the default Mailpit.
* ``test_wrong_password_and_guards``: credentials-rejected, the fixed host and port
  refusals, a wrong or missing own password, an import that changes the host, and the refusals of a
  non-admin and of an admin's personal access token.
* ``test_graph_send_and_modes``: a Graph setup against the fake Graph (``saveToSentItems`` true,
  sent from the configured mailbox), its 403 and its 429 modes.
* ``test_canary_secrets_never_leave``: a planted SMTP password and Graph client secret appear in
  no body, header, export, about answer, 422, audit result or identity and mail log line.
* ``test_status_and_audit``: last test and last send in the Settings read, and the public
  audit query with the admin as actor and no secret.
* ``test_entra_step_up_path``: an Entra Global admin (Alice, granted for the run) saves mail with
  the grant of a fresh Microsoft sign-in; the nonce and the grant are single use.

The send and the ETag read of the tracer go straight to the services on the backend network (like
the other e2e tests); everything else goes through the gateway like a browser. Passwords come from
the e2e secrets, never from the code. The fake Graph and the mail setup are restored in
``finally``, so every journey is re-runnable on a warm stack.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import pytest_asyncio

if TYPE_CHECKING:
    from conftest import E2EUser, FakeGraph, Mailpit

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
        assert saved.json()["mail"]["secrets"] == {
            "smtp_password": "set",
            "graph_client_secret": "not-set",
        }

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


# --- the journeys of plan 17-13 -----------------------------------------------------------------

IDENTITY = "/api/v1/identity"
SETTINGS = f"{IDENTITY}/settings"
MAIL_TEST = f"{MAIL_SETTINGS}/test"
STEP_UP_START = f"{MAIL_SETTINGS}/step-up/start"
STEP_UP = f"{MAIL_SETTINGS}/step-up"
ME = f"{IDENTITY}/me"
ME_EMAIL = f"{ME}/email"
FOLDERS = f"{IDENTITY}/folders"
PATS = f"{IDENTITY}/pats"
AUDIT_EVENTS = "/api/v1/audit/events"
CONTRACTS = "/api/v1/contracts/contracts"
CARDS = "/api/v1/contracts/cards"
YAML = "application/yaml"
NOTICE_WAIT_S = 60.0
STATUS_WAIT_S = 30.0
TEST_SUBJECT = "[Contractum] Mail setup test"
PROBLEM = "urn:dc:problem:"
HOST_REFUSED = "This host could not be used."
PORT_REFUSED = "This port is not allowed."
# The fake Graph's seed tenant, the mail app registration it accepts (compose.yaml) and a mailbox.
GRAPH_TENANT = "11111111-2222-4333-8444-555555555555"
GRAPH_CLIENT_ID = "7c1e5d2a-4b8f-4a36-9e0d-3f2a6b1c8d54"
GRAPH_MAILBOX = "sender@dev.example"
ENTRA_TENANT = GRAPH_TENANT
ALICE_OID = "a11ce000-0000-4000-8000-000000000001"
ENTRA_DATA_ENG_GROUP = "9a0f0000-0000-4000-8000-0000000000a1"


def _problem_slug(response: httpx.Response) -> str:
    assert response.headers["content-type"].startswith("application/problem+json"), (
        response.headers,
        response.text,
    )
    found = str(response.json()["type"])
    assert found.startswith(PROBLEM), found
    return found.removeprefix(PROBLEM)


def _graph_secret() -> str:
    """The fake Graph's mail app secret, from the e2e secrets."""
    return (SECRETS / "mail_graph_client_secret").read_text(encoding="utf-8").strip()


def _smtp_values(host: str = CATCHER_HOST, port: int = CATCHER_PORT) -> dict[str, Any]:
    return {
        "provider": "smtp",
        "smtp": {"host": host, "port": port, "tls": "starttls", "username": CATCHER_USER},
    }


def _graph_values(expires_on: str | None = None) -> dict[str, Any]:
    graph: dict[str, Any] = {
        "tenant_id": GRAPH_TENANT,
        "client_id": GRAPH_CLIENT_ID,
        "mailbox": GRAPH_MAILBOX,
    }
    if expires_on is not None:
        graph["secret_expires_at"] = expires_on
    return {"provider": "graph", "graph": graph}


@dataclass(frozen=True)
class MailAdmin:
    """A temporary local Global admin: own password, own email, own test-email quota."""

    user: E2EUser
    token: str
    email: str

    @property
    def headers(self) -> Headers:
        return _bearer(self.token)

    @property
    def password(self) -> str:
        return self.user.password

    @property
    def principal_id(self) -> str:
        return self.user.principal_id


async def _root_id(gateway: httpx.AsyncClient, headers: Headers) -> str:
    roots = await gateway.get(FOLDERS, params={"limit": 1}, headers=headers)
    assert roots.status_code == 200, roots.text
    root = roots.json()["items"][0]
    assert root["kind"] == "root"
    return str(root["id"])


async def _mail_section(gateway: httpx.AsyncClient, headers: Headers) -> dict[str, Any]:
    """The ``mail`` section of ``GET /settings`` (values, ETag and the write-only state)."""
    listed = await gateway.get(SETTINGS, headers=headers)
    assert listed.status_code == 200, listed.text
    section: dict[str, Any] = next(s for s in listed.json()["sections"] if s["section"] == "mail")
    return section


async def _put_mail(
    gateway: httpx.AsyncClient,
    headers: Headers,
    *,
    values: dict[str, Any],
    secrets: dict[str, str],
    password: str | None = None,
    grant: str | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {"values": values, "secrets": secrets}
    if password is not None:
        body["current_password"] = password
    if grant is not None:
        body["step_up_grant"] = grant
    etag = str((await _mail_section(gateway, headers))["etag"])
    return await gateway.put(MAIL_SETTINGS, json=body, headers={**headers, "If-Match": etag})


async def _reset_mail(gateway: httpx.AsyncClient, headers: Headers) -> None:
    etag = str((await _mail_section(gateway, headers))["etag"])
    response = await gateway.delete(MAIL_SETTINGS, headers={**headers, "If-Match": etag})
    assert response.status_code == 200, response.text


async def _test_mail(gateway: httpx.AsyncClient, headers: Headers) -> httpx.Response:
    """The test email: an empty body, the address is the caller's own."""
    return await gateway.post(MAIL_TEST, json={}, headers=headers)


@pytest_asyncio.fixture
async def mail_admin(
    gateway: httpx.AsyncClient, admin_token: str, users: Any
) -> AsyncIterator[MailAdmin]:
    """A fresh local user with Global admin at ROOT and an email address of their own.

    A new principal per journey has its own login throttle and its own test-email quota (5 per 10
    minutes), so the journeys neither lock the real admin out nor use up each other's quota. The
    shared mail setup is reset and the grant revoked when the journey ends.
    """
    admin = _bearer(admin_token)
    root_id = await _root_id(gateway, admin)
    user = await users.create("mailadm")
    granted = await gateway.post(
        f"{FOLDERS}/{root_id}/grants",
        json={"principal_type": "user", "principal_id": user.principal_id, "role": "global_admin"},
        headers=admin,
    )
    assert granted.status_code == 201, granted.text
    token = await users.token(user)
    email = f"{user.username}@example.test"
    stored = await gateway.put(ME_EMAIL, json={"email": email}, headers=_bearer(token))
    assert stored.status_code == 200, stored.text
    assert stored.json()["email"] == email
    try:
        yield MailAdmin(user=user, token=token, email=email)
    finally:
        try:
            await _reset_mail(gateway, _bearer(token))
        finally:
            revoked = await gateway.delete(
                f"{IDENTITY}/grants/{granted.json()['id']}", headers=admin
            )
            assert revoked.status_code == 204, revoked.text


# --- a real subscription notice (the notifier key path) -----------------------------------------


def _sunset(days: int = 90) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


def _contract_yaml(odcs_id: str, name: str, version: str) -> bytes:
    text = f"""kind: DataContract
id: {odcs_id}
apiVersion: v3.2.0
name: {name}
version: "{version}"
status: active
domain: mail
tags: [phase17]
description:
  purpose: Phase 17 mail journey.
schema:
  - name: facts
    physicalType: table
    properties:
      - name: fact_id
        logicalType: string
"""
    return text.encode("utf-8")


async def _folder(gateway: httpx.AsyncClient, headers: Headers, parent_id: str, slug: str) -> str:
    response = await gateway.post(
        FOLDERS,
        json={"parent_id": parent_id, "slug": slug, "display_name": f"Phase 17 {slug}"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _grant(
    gateway: httpx.AsyncClient, headers: Headers, folder_id: str, principal_id: str, role: str
) -> None:
    response = await gateway.post(
        f"{FOLDERS}/{folder_id}/grants",
        json={"principal_type": "user", "principal_id": principal_id, "role": role},
        headers=headers,
    )
    assert response.status_code == 201, response.text


@dataclass(frozen=True)
class NoticeWorld:
    """Two teams: the owner publishes in ``team_a``, the consumer's cards live in ``team_b``."""

    owner: Headers
    consumer: Headers
    team_a: str
    team_b: str


async def _notice_world(
    gateway: httpx.AsyncClient, admin: Headers, users: Any, run: str
) -> NoticeWorld:
    root_id = await _root_id(gateway, admin)
    teams: list[str] = []
    for slug in (f"p17a-{run}", f"p17b-{run}"):
        org = await _folder(gateway, admin, root_id, slug)
        project = await _folder(gateway, admin, org, "data")
        teams.append(await _folder(gateway, admin, project, "team"))
    team_a, team_b = teams
    owner = await users.create("p17own")
    consumer = await users.create("p17con")
    await _grant(gateway, admin, team_a, owner.principal_id, "team_admin")
    await _grant(gateway, admin, team_b, consumer.principal_id, "consumer")
    await _grant(gateway, admin, team_a, consumer.principal_id, "consumer")
    return NoticeWorld(
        owner=_bearer(await users.token(owner)),
        consumer=_bearer(await users.token(consumer)),
        team_a=team_a,
        team_b=team_b,
    )


async def _deprecation_notice(
    gateway: httpx.AsyncClient, world: NoticeWorld, run: str, label: str
) -> str:
    """Publish a contract, pin an email card to it and deprecate it: the contracts worker mails
    the card's one contact through the mail service with the notifier key. Returns the address."""
    odcs_id = f"urn:datacontract:phase17:{uuid.uuid4()}"
    created = await gateway.post(
        f"/api/v1/contracts/folders/{world.team_a}/contracts",
        content=_contract_yaml(odcs_id, f"Mail {odcs_id[-8:]}", "1.0.0"),
        headers={**world.owner, "Content-Type": YAML},
    )
    assert created.status_code == 201, created.text
    contract_id = str(created.json()["contract"]["id"])
    draft = created.json()["draft"]
    published = await gateway.post(
        f"{CONTRACTS}/{contract_id}/drafts/{draft['id']}/publish",
        headers={**world.owner, "If-Match": draft["etag"]},
    )
    assert published.status_code == 201, published.text

    contact = f"notice-{label}-{run}@example.test"
    card = await gateway.post(
        f"/api/v1/contracts/folders/{world.team_b}/cards",
        json={
            "name": f"mail-{label}-{run}",
            "description": "Receives the Phase 17 journey's notice.",
            "contacts": [{"name": "Contact", "kind": "email", "value": contact}],
            "email_enabled": True,
        },
        headers=world.consumer,
    )
    assert card.status_code == 201, card.text
    pinned = await gateway.post(
        f"{CARDS}/{card.json()['id']}/subscriptions",
        json={"contract_id": contract_id, "version": "1.0.0"},
        headers=world.consumer,
    )
    assert pinned.status_code == 201, pinned.text
    deprecated = await gateway.post(
        f"{CONTRACTS}/{contract_id}/versions/1.0.0/deprecate",
        json={"sunset_date": _sunset()},
        headers=world.owner,
    )
    assert deprecated.status_code == 200, deprecated.text
    return contact


async def test_smtp_admin_setup_test_and_notice(
    gateway: httpx.AsyncClient,
    admin_token: str,
    users: Any,
    mail_admin: MailAdmin,
    mailpit: Mailpit,
    mailpit_auth: Mailpit,
    wait_for: Callable[..., Any],
) -> None:
    run = uuid.uuid4().hex[:10]
    me = await gateway.get(ME, headers=mail_admin.headers)
    assert me.status_code == 200, me.text
    assert me.json()["email"] == mail_admin.email
    world = await _notice_world(gateway, _bearer(admin_token), users, run)
    password = _login_password()
    try:
        saved = await _put_mail(
            gateway,
            mail_admin.headers,
            values=_smtp_values(),
            secrets={"smtp_password": password},
            password=mail_admin.password,
        )
        assert saved.status_code == 200, saved.text
        state = saved.json()["mail"]
        assert (state["source"], state["active_method"]) == ("admin", "smtp")
        assert state["secrets"] == {"smtp_password": "set", "graph_client_secret": "not-set"}
        assert password not in saved.text

        tested = await _test_mail(gateway, mail_admin.headers)
        assert tested.status_code == 200, tested.text
        assert tested.json()["outcome"] == "accepted"
        assert tested.json()["sent_to"] == mail_admin.email
        arrived = await wait_for(
            lambda: mailpit_auth.search(f"to:{mail_admin.email}"),
            DELIVERY_WAIT_S,
            description="the test email at the TLS and password server",
        )
        assert [message["Subject"] for message in arrived] == [TEST_SUBJECT]
        assert await mailpit.search(f"to:{mail_admin.email}") == []

        # A real notice: the contracts worker hands it to the mail service with the notifier key,
        # and the stored setup carries it too.
        contact = await _deprecation_notice(gateway, world, run, "stored")
        noticed = await wait_for(
            lambda: mailpit_auth.search(f"to:{contact}"),
            NOTICE_WAIT_S,
            description="the subscription notice at the TLS and password server",
        )
        assert len(noticed) == 1
        assert await mailpit.search(f"to:{contact}") == []
    finally:
        await _reset_mail(gateway, mail_admin.headers)

    # No restart of any service: the next notice reads the cleared setup and uses the default.
    after = await _deprecation_notice(gateway, world, run, "default")
    default = await wait_for(
        lambda: mailpit.search(f"to:{after}"),
        NOTICE_WAIT_S,
        description="the subscription notice at the default catcher",
    )
    assert len(default) == 1
    assert await mailpit_auth.search(f"to:{after}") == []


async def test_wrong_password_and_guards(
    gateway: httpx.AsyncClient,
    non_admin_token: str,
    mail_admin: MailAdmin,
    mailpit: Mailpit,
    mailpit_auth: Mailpit,
) -> None:
    run = uuid.uuid4().hex[:10]
    good = _login_password()
    own = mail_admin.password
    headers = mail_admin.headers
    try:
        # A wrong stored password is the outcome credentials-rejected, never a fallback.
        saved = await _put_mail(
            gateway,
            headers,
            values=_smtp_values(),
            secrets={"smtp_password": f"wrong-{run}"},
            password=own,
        )
        assert saved.status_code == 200, saved.text
        tested = await _test_mail(gateway, headers)
        assert tested.status_code == 200, tested.text
        assert tested.json()["outcome"] == "credentials-rejected"
        assert tested.json()["sent_to"] is None
        assert await mailpit_auth.search(f"to:{mail_admin.email}") == []
        assert await mailpit.search(f"to:{mail_admin.email}") == []

        # The destination guards answer fixed messages at the field, whatever the cause.
        for values, pointer, detail in (
            (_smtp_values(host="127.0.0.1"), "/body/values/smtp/host", HOST_REFUSED),
            (_smtp_values(port=1025), "/body/values/smtp/port", PORT_REFUSED),
        ):
            refused = await _put_mail(
                gateway, headers, values=values, secrets={"smtp_password": good}, password=own
            )
            assert refused.status_code == 422, refused.text
            assert _problem_slug(refused) == "validation-error"
            assert refused.json()["errors"] == [{"pointer": pointer, "detail": detail}]
            assert "127.0.0.1" not in refused.text  # the host is never echoed

        # A change is confirmed with the admin's own password.
        wrong = await _put_mail(
            gateway,
            headers,
            values=_smtp_values(),
            secrets={"smtp_password": good},
            password=f"not-the-password-{run}",
        )
        assert wrong.status_code == 403, wrong.text
        assert _problem_slug(wrong) == "step-up-invalid"
        missing = await _put_mail(
            gateway, headers, values=_smtp_values(), secrets={"smtp_password": good}
        )
        assert missing.status_code == 403, missing.text
        assert _problem_slug(missing) == "step-up-required"

        # An import cannot say where mail goes: the changed host is refused, nothing is applied.
        exported = await gateway.get(f"{SETTINGS}/export", headers=headers)
        assert exported.status_code == 200, exported.text
        document = exported.json()
        document["sections"]["mail"]["smtp"]["host"] = "elsewhere.example"
        dry = await gateway.post(
            f"{SETTINGS}/import", params={"dry_run": "true"}, json=document, headers=headers
        )
        assert dry.status_code == 422, dry.text
        assert _problem_slug(dry) == "settings-import-invalid"
        assert dry.json()["errors"][0]["pointer"] == "/sections/mail/smtp/host"
        combined = (await gateway.get(SETTINGS, headers=headers)).json()["etag"]
        applied = await gateway.post(
            f"{SETTINGS}/import",
            params={"dry_run": "false"},
            json=document,
            headers={**headers, "If-Match": str(combined)},
        )
        assert applied.status_code == 422, applied.text
        assert _problem_slug(applied) == "settings-import-invalid"
        stored = await _mail_section(gateway, headers)
        assert stored["values"]["smtp"]["host"] == CATCHER_HOST

        # A caller without the right and a personal access token (interactive sessions only) are
        # refused on all three routes, with a valid body so only the permission can be the cause.
        pat = await gateway.post(
            PATS,
            json={
                "name": f"p17-{run}",
                "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            },
            headers=headers,
        )
        assert pat.status_code == 201, pat.text
        etag = str(stored["etag"])
        for caller in (_bearer(non_admin_token), _bearer(str(pat.json()["token"]))):
            body = {
                "values": _smtp_values(),
                "secrets": {"smtp_password": good},
                "current_password": own,
            }
            put = await gateway.put(MAIL_SETTINGS, json=body, headers={**caller, "If-Match": etag})
            assert put.status_code == 403, put.text
            delete = await gateway.delete(MAIL_SETTINGS, headers={**caller, "If-Match": etag})
            assert delete.status_code == 403, delete.text
            probe = await gateway.post(MAIL_TEST, json={}, headers=caller)
            assert probe.status_code == 403, probe.text
        assert (await _mail_section(gateway, headers))["etag"] == etag  # nothing changed
    finally:
        await _reset_mail(gateway, headers)


async def test_graph_send_and_modes(
    gateway: httpx.AsyncClient,
    internal: Callable[[str], httpx.AsyncClient],
    mail_admin: MailAdmin,
    fake_graph: FakeGraph,
) -> None:
    run = uuid.uuid4().hex[:10]
    headers = mail_admin.headers
    await fake_graph.reset()
    try:
        secret = _graph_secret()
        saved = await _put_mail(
            gateway,
            headers,
            values=_graph_values(),
            secrets={"graph_client_secret": secret},
            password=mail_admin.password,
        )
        assert saved.status_code == 200, saved.text
        state = saved.json()["mail"]
        assert (state["source"], state["active_method"]) == ("admin", "graph")
        assert state["secrets"] == {"smtp_password": "not-set", "graph_client_secret": "set"}
        assert secret not in saved.text

        tested = await _test_mail(gateway, headers)
        assert tested.status_code == 200, tested.text
        assert tested.json()["outcome"] == "accepted"
        assert tested.json()["sent_to"] == mail_admin.email
        sent = await fake_graph.mail_sent()
        assert len(sent) == 1, sent
        assert sent[0]["saveToSentItems"] is True
        assert sent[0]["mailbox"] == GRAPH_MAILBOX
        assert sent[0]["from"]["address"] == GRAPH_MAILBOX
        assert sent[0]["toRecipients"] == [mail_admin.email]
        assert sent[0]["subject"] == TEST_SUBJECT

        # Microsoft refuses to send as the mailbox: a closed outcome, nothing recorded.
        await fake_graph.mail_mode("403")
        forbidden = await _test_mail(gateway, headers)
        assert forbidden.status_code == 200, forbidden.text
        assert forbidden.json()["outcome"] == "graph-forbidden"
        assert forbidden.json()["sent_to"] is None
        assert len(await fake_graph.mail_sent()) == 1

        # One 429 with Retry-After: the mail service waits and sends again (it cannot duplicate).
        await fake_graph.mail_mode("429")
        subject = f"Throttled{run}"
        retried = await _send(internal, mail_admin.token, subject, mail_admin.email)
        assert retried.status_code == 200, retried.text
        assert (retried.json()["accepted"], retried.json()["refused"]) == (1, 0)
        assert [record["subject"] for record in await fake_graph.mail_sent()].count(subject) == 1
    finally:
        await fake_graph.reset()
        await _reset_mail(gateway, headers)


# --- the canary: a planted secret must leave through no channel ---------------------------------


def _forms(canary: str) -> list[str]:
    """The canary as text, hex and base64 (standard and URL-safe, at all three byte alignments)."""
    raw = canary.encode()
    found = [canary, raw.hex()]
    for shift in range(3):
        for encode in (base64.b64encode, base64.urlsafe_b64encode):
            encoded = encode(b"\0" * shift + raw).decode()
            found.append(encoded[4:-4])  # only whole groups that hold canary bytes alone
    return found


class Channels:
    """Everything the journey could see leave the platform, as labelled text."""

    def __init__(self) -> None:
        self.parts: list[tuple[str, str]] = []

    def take(self, label: str, response: httpx.Response) -> httpx.Response:
        self.parts.append((f"{label} body", response.text))
        self.parts.append((f"{label} headers", json.dumps(dict(response.headers))))
        return response

    def add(self, label: str, text: str) -> None:
        self.parts.append((label, text))

    def leaks(self, canaries: list[str]) -> list[str]:
        return [
            f"{label} carries a canary ({needle[:12]}...)"
            for canary in canaries
            for needle in _forms(canary)
            for label, text in self.parts
            if needle in text
        ]


def test_the_canary_search_finds_a_canary_that_is_there() -> None:
    """A guard against a vacuous canary test: each encoded form is found when it is present."""
    canary = f"canary-{uuid.uuid4()}"
    for needle in _forms(canary):
        channels = Channels()
        channels.add("leaky", f"prefix {needle} suffix")
        assert channels.leaks([canary]), needle


async def test_canary_secrets_never_leave(
    gateway: httpx.AsyncClient,
    internal: Callable[[str], httpx.AsyncClient],
    mail_admin: MailAdmin,
    fake_graph: FakeGraph,
    compose: Any,
    wait_for: Callable[..., Any],
) -> None:
    started = int(time.time()) - 2
    smtp_canary = f"canary-smtp-{uuid.uuid4()}"
    graph_canary = f"canary-graph-{uuid.uuid4()}"
    headers = mail_admin.headers
    channels = Channels()
    await fake_graph.reset()
    try:
        # The canaries are real wrong secrets: each server refuses them, which is the path that
        # logs and answers the most.
        smtp = channels.take(
            "PUT smtp",
            await _put_mail(
                gateway,
                headers,
                values=_smtp_values(),
                secrets={"smtp_password": smtp_canary},
                password=mail_admin.password,
            ),
        )
        assert smtp.status_code == 200, smtp.text
        smtp_test = channels.take("test smtp", await _test_mail(gateway, headers))
        assert smtp_test.json()["outcome"] == "credentials-rejected"
        internal_smtp = channels.take(
            "internal send smtp",
            await _send(internal, mail_admin.token, "Canary", mail_admin.email),
        )
        assert internal_smtp.status_code == 503, internal_smtp.text
        channels.take(
            "GET internal config smtp",
            await internal("identity").get(MAIL_CONFIG, headers=headers),
        )

        wrong = channels.take(
            "PUT wrong password",
            await _put_mail(
                gateway,
                headers,
                values=_graph_values(),
                secrets={"graph_client_secret": graph_canary},
                password=f"canary-wrong-{uuid.uuid4()}",
            ),
        )
        assert wrong.status_code == 403, wrong.text
        oversize = (smtp_canary + "a" * 300)[:257]
        refused = channels.take(
            "PUT 257 bytes",
            await _put_mail(
                gateway,
                headers,
                values=_smtp_values(),
                secrets={"smtp_password": oversize},
                password=mail_admin.password,
            ),
        )
        assert refused.status_code == 422, refused.text

        graph = channels.take(
            "PUT graph",
            await _put_mail(
                gateway,
                headers,
                values=_graph_values(),
                secrets={"graph_client_secret": graph_canary},
                password=mail_admin.password,
            ),
        )
        assert graph.status_code == 200, graph.text
        graph_test = channels.take("test graph", await _test_mail(gateway, headers))
        assert graph_test.json()["outcome"] == "graph-token-refused"
        channels.take(
            "GET internal config graph",
            await internal("identity").get(MAIL_CONFIG, headers=headers),
        )

        channels.take("GET settings", await gateway.get(SETTINGS, headers=headers))
        channels.take("GET export", await gateway.get(f"{SETTINGS}/export", headers=headers))
        channels.take("GET about", await gateway.get(f"{SETTINGS}/about", headers=headers))
        channels.take("GET me", await gateway.get(ME, headers=headers))
        channels.take("DELETE", await _delete_mail(gateway, headers))

        # The public audit query: the saves and the tests, with the admin as the actor.
        async def trail() -> httpx.Response | None:
            events = await gateway.get(
                AUDIT_EVENTS,
                params={"actor_id": mail_admin.principal_id, "action": "settings.", "limit": 200},
                headers=headers,
            )
            assert events.status_code == 200, events.text
            actions = [event["action"] for event in events.json()["items"]]
            enough = actions.count("settings.updated") >= 3 and "settings.mail_test" in actions
            return events if enough else None

        channels.take(
            "audit query",
            await wait_for(trail, 30.0, description="the mail audit events of this journey"),
        )

        for service in ("identity", "mail"):
            raw = compose.container(service).logs(since=started)
            channels.add(f"{service} log", raw.decode("utf-8", errors="replace"))
    finally:
        await fake_graph.reset()
        await _reset_mail(gateway, headers)

    assert channels.leaks([smtp_canary, graph_canary]) == []
    assert len(channels.parts) > 20  # the search ran over real material
    assert any(label.endswith("log") and text for label, text in channels.parts)


async def _delete_mail(gateway: httpx.AsyncClient, headers: Headers) -> httpx.Response:
    etag = str((await _mail_section(gateway, headers))["etag"])
    return await gateway.delete(MAIL_SETTINGS, headers={**headers, "If-Match": etag})


# --- last test, last send and the audit trail ---------------------------------------------------


async def test_status_and_audit(
    gateway: httpx.AsyncClient,
    internal: Callable[[str], httpx.AsyncClient],
    mail_admin: MailAdmin,
    wait_for: Callable[..., Any],
) -> None:
    run = uuid.uuid4().hex[:10]
    headers = mail_admin.headers
    wrong_password = f"wrong-{run}"

    async def last_send(outcome: str) -> dict[str, Any] | None:
        mail = (await _mail_section(gateway, headers))["mail"]
        found = mail["last_send"]
        return found if found is not None and found["outcome"] == outcome else None

    try:
        # The mail service reports each send's outcome; it is written when the outcome changes.
        saved = await _put_mail(
            gateway,
            headers,
            values=_smtp_values(),
            secrets={"smtp_password": wrong_password},
            password=mail_admin.password,
        )
        assert saved.status_code == 200, saved.text
        refused = await _send(internal, mail_admin.token, f"Status{run}", mail_admin.email)
        assert refused.status_code == 503, refused.text
        rejected = await wait_for(
            lambda: last_send("credentials-rejected"),
            STATUS_WAIT_S,
            description="the last send to read credentials-rejected",
        )
        assert rejected["at"] is not None

        fixed = await _put_mail(
            gateway,
            headers,
            values=_smtp_values(),
            secrets={"smtp_password": _login_password()},
            password=mail_admin.password,
        )
        assert fixed.status_code == 200, fixed.text
        tested = await _test_mail(gateway, headers)
        assert tested.status_code == 200, tested.text
        assert tested.json()["outcome"] == "accepted"
        accepted = await wait_for(
            lambda: last_send("accepted"),
            STATUS_WAIT_S,
            description="the last send to read accepted",
        )
        assert accepted["at"] is not None
        mail = (await _mail_section(gateway, headers))["mail"]
        assert mail["last_test"]["outcome"] == "accepted"
        assert mail["last_test"]["at"] is not None

        async def events() -> list[dict[str, Any]] | None:
            found = await gateway.get(
                AUDIT_EVENTS,
                params={"actor_id": mail_admin.principal_id, "action": "settings.", "limit": 200},
                headers=headers,
            )
            assert found.status_code == 200, found.text
            items: list[dict[str, Any]] = found.json()["items"]
            actions = [item["action"] for item in items]
            enough = actions.count("settings.updated") >= 2 and "settings.mail_test" in actions
            return items if enough else None

        trail = await wait_for(events, 30.0, description="the settings audit events")
        assert {event["actor"]["id"] for event in trail} == {mail_admin.principal_id}
        assert {event["action"] for event in trail} >= {"settings.updated", "settings.mail_test"}
        test_event = next(e for e in trail if e["action"] == "settings.mail_test")
        assert test_event["after"] == {"outcome": "accepted"}
        dump = json.dumps(trail)
        for secret in (wrong_password, _login_password(), mail_admin.password):
            assert secret not in dump
    finally:
        await _reset_mail(gateway, headers)


# --- an Entra Global admin: Microsoft re-authentication ------------------------------------------


def _unverified_claims(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    claims: dict[str, Any] = json.loads(
        base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    )
    return claims


async def _alice_grant(gateway: httpx.AsyncClient, admin: Headers, root_id: str) -> str:
    """Alice (an Entra user admitted through the Data Eng group) as Global admin at ROOT, for the
    run only; returns the grant id. A grant left by an aborted run is found and reused."""
    principal_id = f"entra:{ENTRA_TENANT}:{ALICE_OID}"
    created = await gateway.post(
        f"{FOLDERS}/{root_id}/grants",
        json={"principal_type": "user", "principal_id": principal_id, "role": "global_admin"},
        headers=admin,
    )
    if created.status_code == 201:
        return str(created.json()["id"])
    assert created.status_code == 409, created.text
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"limit": 100}
        if cursor is not None:
            params["cursor"] = cursor
        page = await gateway.get(f"{FOLDERS}/{root_id}/grants", params=params, headers=admin)
        assert page.status_code == 200, page.text
        for item in page.json()["items"]:
            if item["principal_id"] == principal_id and item["role"] == "global_admin":
                return str(item["id"])
        cursor = page.json()["next_cursor"]
        assert cursor is not None, "alice's grant is a conflict but is not listed"


async def test_entra_step_up_path(
    gateway: httpx.AsyncClient,
    admin_token: str,
    mail_admin: MailAdmin,
    entra_token: Callable[[str], Awaitable[str]],
    entra_id_token: Callable[[str], Awaitable[str]],
    fake_graph: FakeGraph,
) -> None:
    await fake_graph.reset()
    admin = _bearer(admin_token)
    root_id = await _root_id(gateway, admin)
    registered = await gateway.post(
        f"{IDENTITY}/entra/groups",
        json={"owner_folder_id": root_id, "object_id": ENTRA_DATA_ENG_GROUP},
        headers=admin,
    )
    assert registered.status_code in (200, 201, 409), registered.text
    alice = _bearer(await entra_token("alice"))
    # Her first request is admitted through the registered group and creates her user record.
    assert (await gateway.get(ME, headers=alice)).status_code == 200
    grant_id = await _alice_grant(gateway, admin, root_id)
    try:
        # A local admin has no Microsoft sign-in to repeat; an Entra admin's address is not theirs
        # to set here.
        local = await gateway.post(STEP_UP_START, headers=mail_admin.headers)
        assert local.status_code == 403, local.text
        assert _problem_slug(local) == "step-up-unavailable"
        external = await gateway.put(ME_EMAIL, json={"email": "alice@example.test"}, headers=alice)
        assert external.status_code == 409, external.text
        assert _problem_slug(external) == "email-managed-externally"

        # Without a grant the save is refused; the grant comes from a fresh sign-in of hers.
        body_secret = {"smtp_password": _login_password()}
        no_grant = await _put_mail(gateway, alice, values=_smtp_values(), secrets=body_secret)
        assert no_grant.status_code == 403, no_grant.text
        assert _problem_slug(no_grant) == "step-up-required"

        started = await gateway.post(STEP_UP_START, headers=alice)
        assert started.status_code == 200, started.text
        id_token = await entra_id_token(started.json()["nonce"])
        claims = _unverified_claims(id_token)
        assert claims.get("oid") == ALICE_OID, (
            "the mock did not mint Alice's step-up ID token: restart mock-oidc so it reads the"
            " stepup-alice mapping of infra/mock-oidc/config.json"
        )
        assert "scp" not in claims, (
            "the mock did not mint Alice's step-up ID token: restart mock-oidc so it reads the"
            " stepup-alice mapping of infra/mock-oidc/config.json"
        )
        assert "auth_time" in claims, (
            "the mock did not mint Alice's step-up ID token: restart mock-oidc so it reads the"
            " stepup-alice mapping of infra/mock-oidc/config.json"
        )
        stepped = await gateway.post(STEP_UP, json={"id_token": id_token}, headers=alice)
        assert stepped.status_code == 200, stepped.text
        grant = str(stepped.json()["grant"])
        # The nonce is single use: the same ID token cannot be turned into a second grant.
        replay = await gateway.post(STEP_UP, json={"id_token": id_token}, headers=alice)
        assert replay.status_code == 403, replay.text
        assert _problem_slug(replay) == "step-up-invalid"

        saved = await _put_mail(
            gateway, alice, values=_smtp_values(), secrets=body_secret, grant=grant
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["mail"]["source"] == "admin"
        assert saved.json()["mail"]["secrets"]["smtp_password"] == "set"
        # The grant is single use as well.
        again = await _put_mail(
            gateway, alice, values=_smtp_values(), secrets=body_secret, grant=grant
        )
        assert again.status_code == 403, again.text
        assert _problem_slug(again) == "step-up-invalid"
    finally:
        try:
            await _reset_mail(gateway, alice)
        finally:
            revoked = await gateway.delete(f"{IDENTITY}/grants/{grant_id}", headers=admin)
            assert revoked.status_code == 204, revoked.text
    # The temporary right is gone: Alice is an ordinary admitted member again.
    gone = await gateway.get(SETTINGS, headers=alice)
    assert gone.status_code == 403, gone.text
