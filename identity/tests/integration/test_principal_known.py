"""``POST /internal/v1/authz/principals/known``: which typed ids name a live principal.

An owner picked in the UI arrives as ``{type, id}``. Contracts must never store one that names
nobody, so it asks here: only refs of an active user, an existing local group or an active Entra
group registration come back, in the order sent, and every other ref is absent with no reason. The
same gate and throttle as ``principals/lookup`` apply.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from dc_auth.authorizer import AuthorizerUnavailable
from dc_auth.authz_wire import PrincipalRef
from dc_auth.principal import Principal
from dc_auth.remote import RemoteAuthorizer
from dc_auth.testing import ENTRA_TENANT_ID
from pydantic import SecretStr

pytestmark = pytest.mark.integration

KNOWN = "/internal/v1/authz/principals/known"
FOLDERS = "/api/v1/identity/folders"
ENTRA_GROUP_OID = "1b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
RETIRED_GROUP_OID = "2b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
ENTRA_USER_OID = "0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
AdminFlow = Callable[[Any, Any], Awaitable[str]]
Sql = Callable[..., list[dict[str, Any]]]
CreateUser = Callable[..., Awaitable[Any]]
CreateGroup = Callable[..., Awaitable[str]]

_ANYONE = Principal(
    id="x:anyone", type="user", display="anyone", issuer="x", subject="anyone", via="jwt"
)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _root(client: Any, admin: str) -> str:
    listed = await client.get(FOLDERS, headers=_bearer(admin))
    return str(next(f["id"] for f in listed.json()["items"] if f["kind"] == "root"))


def _register_entra(sql: Sql, db_url: str, root: str) -> None:
    for oid, name, active in (
        (ENTRA_GROUP_OID, "Data Platform", True),
        (RETIRED_GROUP_OID, "Retired", False),
    ):
        sql(
            db_url,
            "INSERT INTO entra_registrations (kind, tenant_id, object_id, owner_folder_id, "
            "display_name, is_active, created_by, updated_by) "
            "VALUES ('group', %s, %s, %s, %s, %s, 'test', 'test')",
            ENTRA_TENANT_ID,
            oid,
            root,
            name,
            active,
        )
    sql(
        db_url,
        "INSERT INTO entra_users (tenant_id, object_id, display_name, preferred_username, "
        "created_by, updated_by) VALUES (%s, %s, 'Known', %s, 'test', 'test')",
        ENTRA_TENANT_ID,
        ENTRA_USER_OID,
        "known@corp.example",
    )


async def test_live_refs_come_back_in_order_and_everything_else_is_absent(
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
        gone = await create_user(client, admin, "gone")
        sql(env.db_url, "UPDATE users SET is_active = false WHERE username = 'gone'")
        group_id = await create_group(client, admin, root, "demo-ledger-editors")
        _register_entra(sql, env.db_url, root)
        entra_user = f"entra:{ENTRA_TENANT_ID}:{ENTRA_USER_OID}"
        refs = [
            {"type": "entra_group", "id": ENTRA_GROUP_OID},
            {"type": "user", "id": ana.principal_id},
            {"type": "user", "id": ana.principal_id},  # a duplicate is answered once
            {"type": "local_group", "id": group_id},
            {"type": "user", "id": entra_user},
            {"type": "user", "id": gone.principal_id},  # deactivated
            {"type": "user", "id": f"local:{uuid.uuid4()}"},  # unknown
            {"type": "user", "id": ana.principal_id.upper()},  # not canonical
            {"type": "user", "id": f"sa:{uuid.uuid4()}"},  # a service account is no owner user
            {"type": "local_group", "id": group_id.upper()},
            {"type": "local_group", "id": str(uuid.uuid4())},
            {"type": "local_group", "id": ana.principal_id},  # the wrong type for the id
            {"type": "entra_group", "id": RETIRED_GROUP_OID},  # inactive registration
            {"type": "entra_group", "id": group_id},  # a local group is no Entra group
        ]
        outbox_before = sql(env.db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]
        resp = await client.post(KNOWN, json={"refs": refs}, headers=_bearer(admin))
        outbox_after = sql(env.db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "known": [
            {"type": "entra_group", "id": ENTRA_GROUP_OID},
            {"type": "user", "id": ana.principal_id},
            {"type": "local_group", "id": group_id},
            {"type": "user", "id": entra_user},
        ]
    }
    assert outbox_after == outbox_before  # a read: nothing is audited or written


async def test_the_bounds_answer_422_without_echoing_any_ref(
    make_identity: Callable[..., Any], asgi_client: Any, admin_token: AdminFlow
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)

        async def post(body: object) -> httpx.Response:
            response: httpx.Response = await client.post(KNOWN, json=body, headers=_bearer(admin))
            return response

        too_many = await post({"refs": [{"type": "user", "id": f"secret-{i}"} for i in range(101)]})
        too_long = await post({"refs": [{"type": "user", "id": "secret-" + "x" * 194}]})
        empty_id = await post({"refs": [{"type": "user", "id": ""}]})
        bad_type = await post({"refs": [{"type": "service_account", "id": "secret-1"}]})
        nul = await post({"refs": [{"type": "user", "id": "secret-\u0000"}]})
        empty = await post({"refs": []})
        extra = await post({"refs": [{"type": "user", "id": "secret-2"}], "names": ["x"]})
        at_cap = await post(
            {
                "refs": [{"type": "user", "id": f"u{i}"} for i in range(99)]
                + [{"type": "user", "id": "y" * 200}]
            }
        )
    for resp in (too_many, too_long, empty_id, bad_type, nul, empty, extra):
        assert resp.status_code == 422, resp.text
        assert "secret-" not in resp.text
        assert resp.json()["type"] == "urn:dc:problem:validation-error"
    assert at_cap.status_code == 200, at_cap.text
    assert at_cap.json() == {"known": []}


async def test_without_an_authz_check_holder_there_is_no_answer(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    bootstrap_token: Callable[[Any, Any], Awaitable[str]],
) -> None:
    env = make_identity()
    body = {"refs": [{"type": "user", "id": "local:00000000-0000-0000-0000-000000000000"}]}
    async with asgi_client(env.app) as client:
        restricted = await bootstrap_token(client, env)  # holds password:rotate only
        refused = await client.post(KNOWN, json=body, headers=_bearer(restricted))
        anonymous = await client.post(KNOWN, json=body)
        forged = await client.post(KNOWN, json=body, headers=_bearer("nonsense"))
    assert refused.status_code == 403, refused.text
    assert anonymous.status_code == 401
    assert forged.status_code == 401
    assert "local:" not in json.dumps([refused.text, anonymous.text, forged.text])


async def test_the_known_check_shares_the_lookup_throttle(
    make_identity: Callable[..., Any], asgi_client: Any, admin_token: AdminFlow
) -> None:
    env = make_identity()
    assert env.settings.principal_resolve_names_per_minute == 1000
    refs = [{"type": "user", "id": f"local:{uuid.uuid4()}"} for _ in range(100)]
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        for _ in range(10):  # 10 x 100 refs: the whole budget
            ok = await client.post(KNOWN, json={"refs": refs}, headers=_bearer(admin))
            assert ok.status_code == 200, ok.text
        throttled = await client.post(KNOWN, json={"refs": refs[:1]}, headers=_bearer(admin))
        lookup = await client.post(
            "/internal/v1/authz/principals/lookup", json={"names": ["x"]}, headers=_bearer(admin)
        )
    assert throttled.status_code == 429, throttled.text
    assert int(throttled.headers["Retry-After"]) >= 1
    assert throttled.json()["type"] == "urn:dc:problem:too-many-requests"
    assert lookup.status_code == 429  # one budget for resolve, lookup and known


async def test_the_client_returns_known_refs_and_fails_closed(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    create_user: CreateUser,
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        ana = await create_user(client, admin, "ana")
        ana_ref = PrincipalRef(type="user", id=ana.principal_id)
        unknown = [PrincipalRef(type="local_group", id=str(uuid.uuid4())) for _ in range(120)]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app)) as http:
            remote = RemoteAuthorizer(
                http, base_url="http://identity", bearer=SecretStr(admin), timeout_s=2.0
            )
            known = await remote.known_principals(_ANYONE, [*unknown, ana_ref, ana_ref])
            down = RemoteAuthorizer(
                http, base_url="http://identity/missing", bearer=SecretStr(admin), timeout_s=2.0
            )
            with pytest.raises(AuthorizerUnavailable):
                await down.known_principals(_ANYONE, [ana_ref])
    assert known == frozenset({ana_ref})
