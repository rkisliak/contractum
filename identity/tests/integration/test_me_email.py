"""``PUT /api/v1/identity/me/email``: a local user sets or clears their own email (phase 17).

The address is the destination of the test email an admin sends from the Mail settings. Only the
caller's own local row changes (interactive sign-in only, no password); an Entra principal is 409
and nothing is written; every effective change writes one ``user.updated`` event whose snapshot
carries the derived ``email_set`` flag and never the address; the answer never echoes a refused
value; ``GET /me`` returns the caller's own address and no other user's.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from dc_auth.testing import ENTRA_TENANT_ID, FakeIssuer

pytestmark = pytest.mark.integration

ME = "/api/v1/identity/me"
EMAIL = f"{ME}/email"
AdminFlow = Callable[[Any, Any], Awaitable[str]]
Sql = Callable[..., list[dict[str, Any]]]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _events(sql: Sql, env: Any) -> list[dict[str, Any]]:
    return sql(
        env.db_url,
        "SELECT action, aggregate_type, aggregate_id, before, after, scope_path "
        "FROM outbox WHERE action = 'user.updated' ORDER BY id",
    )


async def test_a_local_user_sets_and_clears_their_own_email_with_audited_writes(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
    sql: Sql,
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        ana = await create_user(client, admin, "ana", display_name="Ana")
        bo = await create_user(client, admin, "bo.lee", display_name="Bo")
        token = await login(client, ana.username, ana.password)

        assert (await client.get(ME, headers=_bearer(token))).json()["email"] is None
        resp = await client.put(EMAIL, json={"email": "admin@example.com"}, headers=_bearer(token))
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["email"] == "admin@example.com"
        assert body["username"] == "ana"
        assert body["principal_id"] == ana.principal_id
        row = sql(env.db_url, "SELECT email, updated_by FROM users WHERE id = %s", ana.id)[0]
        assert row == {"email": "admin@example.com", "updated_by": ana.principal_id}

        mine = await client.get(ME, headers=_bearer(token))
        assert mine.json()["email"] == "admin@example.com"
        theirs = await client.get(
            ME, headers=_bearer(await login(client, bo.username, bo.password))
        )
        assert theirs.json()["email"] is None  # never another user's

        stored = _events(sql, env)
        assert len(stored) == 1
        event = stored[0]
        assert event["aggregate_type"] == "user"
        assert str(event["aggregate_id"]) == ana.id
        assert event["before"]["email_set"] is False
        assert event["after"]["email_set"] is True
        assert "email" not in event["after"]
        assert "admin@example.com" not in json.dumps(event, default=str)
        root = sql(env.db_url, "SELECT id FROM folder WHERE kind = 'root'")[0]["id"]
        assert [str(item) for item in event["scope_path"]] == [str(root)]

        patched = await client.patch(ME, json={"display_name": "Ana S"}, headers=_bearer(token))
        assert patched.json()["email"] == "admin@example.com"

        cleared = await client.put(EMAIL, json={"email": None}, headers=_bearer(token))
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["email"] is None
        assert sql(env.db_url, "SELECT email FROM users WHERE id = %s", ana.id)[0]["email"] is None
        assert (await client.get(ME, headers=_bearer(token))).json()["email"] is None
    events = _events(sql, env)
    assert len(events) == 2
    assert events[1]["before"]["email_set"] is True
    assert events[1]["after"]["email_set"] is False


async def test_the_current_value_again_is_a_noop_without_an_event(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
    sql: Sql,
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        ana = await create_user(client, admin, "ana", display_name="Ana")
        token = await login(client, ana.username, ana.password)
        nothing = await client.put(EMAIL, json={"email": None}, headers=_bearer(token))
        first = await client.put(EMAIL, json={"email": "a@example.com"}, headers=_bearer(token))
        stamp = sql(env.db_url, "SELECT updated_at FROM users WHERE id = %s", ana.id)[0]
        again = await client.put(EMAIL, json={"email": "a@example.com"}, headers=_bearer(token))
    assert nothing.status_code == first.status_code == again.status_code == 200
    assert again.json() == first.json()
    assert len(_events(sql, env)) == 1
    assert sql(env.db_url, "SELECT updated_at FROM users WHERE id = %s", ana.id)[0] == stamp


async def test_refusals_without_a_change_or_an_event(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    bootstrap_token: Callable[[Any, Any], Awaitable[str]],
    admin_token: AdminFlow,
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
    create_pat: Callable[..., Awaitable[dict[str, Any]]],
    sql: Sql,
) -> None:
    env = make_identity()
    body = {"email": "mallory@example.com"}
    async with asgi_client(env.app) as client:
        restricted = await bootstrap_token(client, env)
        gated = await client.put(EMAIL, json=body, headers=_bearer(restricted))
        assert gated.status_code == 403, gated.text
        assert gated.json()["type"] == "urn:dc:problem:password-rotation-required"

        admin = await admin_token(client, env)
        ana = await create_user(client, admin, "ana", display_name="Ana")
        token = await login(client, ana.username, ana.password)
        assert (await client.put(EMAIL, json=body)).status_code == 401

        pat = await create_pat(client, token)
        by_pat = await client.put(EMAIL, json=body, headers=_bearer(pat["token"]))
        assert by_pat.status_code == 403, by_pat.text
        assert by_pat.json()["type"] == "urn:dc:problem:interactive-session-required"
        assert sql(env.db_url, "SELECT email FROM users WHERE id = %s", ana.id)[0]["email"] is None
    assert _events(sql, env) == []


async def test_an_entra_user_gets_409_and_nothing_is_written(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    fake_issuer: FakeIssuer,
    sql: Sql,
) -> None:
    env = make_identity()
    oid = str(uuid.uuid4())
    env.directory.add_principal("user", oid, tenant_id=ENTRA_TENANT_ID, groups=())
    sql(
        env.db_url,
        "INSERT INTO entra_registrations (kind, tenant_id, object_id, owner_folder_id, "
        "display_name, is_active, directly_registered, created_by, updated_by) "
        "VALUES ('user', %s, %s, NULL, 'Entra Eve', true, true, 'test', 'test')",
        ENTRA_TENANT_ID,
        oid,
    )
    async with asgi_client(env.app) as client:
        await admin_token(client, env)
        token = fake_issuer.mint_entra(oid, name="Entra Eve")
        resp = await client.put(EMAIL, json={"email": "eve@example.com"}, headers=_bearer(token))
        mine = await client.get(ME, headers=_bearer(token))
    assert resp.status_code == 409, resp.text
    assert resp.json()["type"] == "urn:dc:problem:email-managed-externally"
    assert "eve@example.com" not in resp.text
    assert mine.json()["email"] is None
    assert _events(sql, env) == []


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "Admin <a@b.example>"},
        {"email": "a@b.example\r\nBcc: x@y.example"},
        {"email": "xq-echo-probe"},
        {"email": "two@@example.com"},
        {"email": " a@example.com"},
        {"email": "a@example.com", "role": "admin"},
        {"email": 42},
        {},
    ],
)
async def test_invalid_addresses_are_422_and_never_echoed(
    payload: dict[str, Any],
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
    sql: Sql,
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        ana = await create_user(client, admin, "ana", display_name="Ana")
        token = await login(client, ana.username, ana.password)
        resp = await client.put(EMAIL, json=payload, headers=_bearer(token))
        assert sql(env.db_url, "SELECT email FROM users WHERE id = %s", ana.id)[0]["email"] is None
    assert resp.status_code == 422, resp.text
    assert resp.json()["type"] == "urn:dc:problem:validation-error"
    for probe in ("xq-echo-probe", "Bcc", "Admin <", "two@@"):
        assert probe not in resp.text
    assert _events(sql, env) == []
