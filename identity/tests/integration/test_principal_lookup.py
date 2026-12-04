"""``POST /internal/v1/authz/principals/lookup``: typed ids of owner names, found only.

An owner is stored as a typed id, so contracts turns a username, e-mail or group name into
``{type, id}`` here. Only a name that matches exactly one active principal is answered; unknown,
deactivated and ambiguous names are absent with no reason. The same gate and throttle as
``principals/resolve`` apply.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from dc_auth.authorizer import AuthorizerUnavailable
from dc_auth.principal import Principal
from dc_auth.remote import RemoteAuthorizer
from dc_auth.testing import ENTRA_TENANT_ID
from pydantic import SecretStr

pytestmark = pytest.mark.integration

LOOKUP = "/internal/v1/authz/principals/lookup"
FOLDERS = "/api/v1/identity/folders"
ENTRA_GROUP_OID = "1b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
ENTRA_USER_OID = "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
AdminFlow = Callable[[Any, Any], Awaitable[str]]
Sql = Callable[..., list[dict[str, Any]]]
CreateUser = Callable[..., Awaitable[Any]]
CreateGroup = Callable[..., Awaitable[str]]
Login = Callable[..., Awaitable[str]]

_ANYONE = Principal(
    id="x:anyone", type="user", display="anyone", issuer="x", subject="anyone", via="jwt"
)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _root(client: Any, admin: str) -> str:
    listed = await client.get(FOLDERS, headers=_bearer(admin))
    return str(next(f["id"] for f in listed.json()["items"] if f["kind"] == "root"))


async def test_users_and_groups_resolve_to_their_canonical_ids(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    sql: Sql,
    create_user: CreateUser,
    create_group: CreateGroup,
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        root = await _root(client, admin)
        ana = await create_user(client, admin, "ana")
        sql(env.db_url, "UPDATE users SET email = %s WHERE username = 'ana'", "ana@example.com")
        group_id = await create_group(client, admin, root, "demo-ledger-editors")
        sql(
            env.db_url,
            "INSERT INTO entra_registrations (kind, tenant_id, object_id, owner_folder_id, "
            "display_name, created_by, updated_by) "
            "VALUES ('group', %s, %s, %s, 'Data Platform', 'test', 'test')",
            ENTRA_TENANT_ID,
            ENTRA_GROUP_OID,
            root,
        )
        sql(
            env.db_url,
            "INSERT INTO entra_users (tenant_id, object_id, display_name, preferred_username, "
            "created_by, updated_by) VALUES (%s, %s, 'Known', %s, 'test', 'test')",
            ENTRA_TENANT_ID,
            ENTRA_USER_OID,
            "known@corp.example",
        )
        outbox_before = sql(env.db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]
        names = [
            "ana",
            " ANA@example.com ",
            "demo-ledger-editors",
            "data platform",
            "Known@Corp.Example",
            "ghost",
        ]
        resp = await client.post(LOOKUP, json={"names": names}, headers=_bearer(admin))
        outbox_after = sql(env.db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "found": {
            "ana": {"type": "user", "id": ana.principal_id},
            " ANA@example.com ": {"type": "user", "id": ana.principal_id},
            "demo-ledger-editors": {"type": "local_group", "id": group_id},
            "data platform": {"type": "entra_group", "id": ENTRA_GROUP_OID},
            "Known@Corp.Example": {
                "type": "user",
                "id": f"entra:{ENTRA_TENANT_ID}:{ENTRA_USER_OID}",
            },
        }
    }
    assert ana.principal_id == f"local:{ana.id}"
    assert outbox_after == outbox_before  # a read: nothing is audited or written


async def test_unknown_ambiguous_and_deactivated_names_are_absent(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    sql: Sql,
    create_user: CreateUser,
    create_group: CreateGroup,
    folder_chain: Callable[..., Awaitable[tuple[str, str, str]]],
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        root = await _root(client, admin)
        org, _, _ = await folder_chain(client, admin, root, "acme")
        await create_user(client, admin, "shared")  # a username equal to a group name
        await create_group(client, admin, root, "shared")
        await create_group(client, admin, root, "twins")  # one name, two owners
        await create_group(client, admin, org, "twins")
        await create_user(client, admin, "gone")
        sql(env.db_url, "UPDATE users SET is_active = false WHERE username = 'gone'")
        sql(
            env.db_url,
            "INSERT INTO entra_registrations (kind, tenant_id, object_id, owner_folder_id, "
            "display_name, is_active, created_by, updated_by) "
            "VALUES ('group', %s, %s, %s, 'Retired', false, 'test', 'test')",
            ENTRA_TENANT_ID,
            ENTRA_GROUP_OID,
            root,
        )
        await create_user(client, admin, "solo")
        resp = await client.post(
            LOOKUP,
            json={"names": ["shared", "twins", "gone", "retired", "nobody", "solo"]},
            headers=_bearer(admin),
        )
    assert resp.status_code == 200, resp.text
    assert list(resp.json()["found"]) == ["solo"]  # found only, never a reason for the rest


async def test_the_bounds_answer_422_without_echoing_any_name(
    make_identity: Callable[..., Any], asgi_client: Any, admin_token: AdminFlow
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        too_many = await client.post(
            LOOKUP, json={"names": [f"secret-{i}" for i in range(101)]}, headers=_bearer(admin)
        )
        too_long = await client.post(
            LOOKUP, json={"names": ["secret-" + "x" * 248]}, headers=_bearer(admin)
        )
        nul = await client.post(LOOKUP, json={"names": ["secret-\u0000"]}, headers=_bearer(admin))
        empty = await client.post(LOOKUP, json={"names": []}, headers=_bearer(admin))
        extra = await client.post(
            LOOKUP, json={"names": ["a"], "owner": "x"}, headers=_bearer(admin)
        )
        at_cap = await client.post(
            LOOKUP,
            json={"names": [f"u{i}" for i in range(99)] + ["x" * 254]},
            headers=_bearer(admin),
        )
    for resp in (too_many, too_long, nul, empty, extra):
        assert resp.status_code == 422, resp.text
        assert "secret-" not in resp.text
        assert resp.json()["type"] == "urn:dc:problem:validation-error"
    assert at_cap.status_code == 200, at_cap.text
    assert at_cap.json() == {"found": {}}


async def test_the_lookup_shares_the_resolve_throttle(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    create_user: CreateUser,
    login: Login,
) -> None:
    env = make_identity()
    assert env.settings.principal_resolve_names_per_minute == 1000
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        alice = await create_user(client, admin, "alice")
        alice_token = await login(client, "alice", alice.password)
        resolve = {"users": [f"u{i}" for i in range(100)], "groups": [f"g{i}" for i in range(100)]}
        for _ in range(4):  # 4 x 200 names through resolve
            ok = await client.post(
                "/internal/v1/authz/principals/resolve", json=resolve, headers=_bearer(admin)
            )
            assert ok.status_code == 200, ok.text
        for _ in range(2):  # and 2 x 100 through lookup: 1000 names, the whole budget
            ok = await client.post(
                LOOKUP, json={"names": [f"n{i}" for i in range(100)]}, headers=_bearer(admin)
            )
            assert ok.status_code == 200, ok.text
        throttled = await client.post(LOOKUP, json={"names": ["one"]}, headers=_bearer(admin))
        other = await client.post(LOOKUP, json={"names": ["one"]}, headers=_bearer(alice_token))
    assert throttled.status_code == 429, throttled.text
    assert int(throttled.headers["Retry-After"]) >= 1
    assert throttled.json()["type"] == "urn:dc:problem:too-many-requests"
    assert "one" not in throttled.json().get("detail", "")
    assert other.status_code == 200, other.text


async def test_without_an_authz_check_holder_there_is_no_answer(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    bootstrap_token: Callable[[Any, Any], Awaitable[str]],
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        restricted = await bootstrap_token(client, env)  # holds password:rotate only
        refused = await client.post(LOOKUP, json={"names": ["admin"]}, headers=_bearer(restricted))
        anonymous = await client.post(LOOKUP, json={"names": ["admin"]})
        forged = await client.post(LOOKUP, json={"names": ["admin"]}, headers=_bearer("nonsense"))
    assert refused.status_code == 403, refused.text
    assert anonymous.status_code == 401
    assert forged.status_code == 401
    assert "local:" not in json.dumps([refused.text, anonymous.text, forged.text])


async def test_the_client_returns_found_names_and_fails_closed(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    create_user: CreateUser,
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        ana = await create_user(client, admin, "ana")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app)) as http:
            remote = RemoteAuthorizer(
                http, base_url="http://identity", bearer=SecretStr(admin), timeout_s=2.0
            )
            names = ["ANA", "ghost", "", "y" * 255, *(f"n{i}" for i in range(120))]
            found = await remote.lookup_principals(_ANYONE, names)
            down = RemoteAuthorizer(
                http, base_url="http://identity/missing", bearer=SecretStr(admin), timeout_s=2.0
            )
            with pytest.raises(AuthorizerUnavailable):
                await down.lookup_principals(_ANYONE, ["ana"])
    assert {k: v.model_dump() for k, v in found.items()} == {
        "ANA": {"type": "user", "id": ana.principal_id}
    }
