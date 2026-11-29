"""The Microsoft re-authentication that lets an Entra admin change mail (phase 17).

An Entra admin starts a step-up (a nonce), signs in again with Microsoft, sends the ID token back
and gets a single-use grant that one mail save spends. The Microsoft side is played by
``dc_auth.testing.FakeIssuer``, which mints ID tokens with any claims, so no test depends on what
the mock Entra server supports.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jwt
import pytest
from dc_auth.jwks import JwksUnavailableError
from dc_auth.testing import ENTRA_AUDIENCE, ENTRA_TENANT_ID, FakeIssuer
from dc_auth.verify import TokenVerifier

pytestmark = pytest.mark.integration

ADMIN_PASSWORD = "an admin password of 30 chars!"  # noqa: S105 - the fixture admin's test password
SMTP_PASSWORD = "correct horse battery staple"  # noqa: S105 - a test value
OID = "5b8e0f4a-1c2d-4e3f-9a7b-6c5d4e3f2a1b"
OTHER_OID = "7c9a1b2d-3e4f-4a5b-8c6d-7e8f9a0b1c2d"
SMTP: dict[str, Any] = {
    "provider": "smtp",
    "smtp": {"host": "smtp.example.com", "port": 587, "tls": "starttls", "username": "mailer"},
}
OTHER_HOST: dict[str, Any] = {
    "provider": "smtp",
    "smtp": {"host": "relay.example.com", "port": 587, "tls": "starttls", "username": "mailer"},
}


def bearer(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def slug(response: Any) -> str:
    return str(response.json()["type"]).rsplit(":", 1)[-1]


def save_body(
    values: dict[str, Any], grant: str | None, password: str | None = SMTP_PASSWORD
) -> dict[str, Any]:
    body: dict[str, Any] = {"values": values, "secrets": {}}
    if password is not None:
        body["secrets"]["smtp_password"] = password
    if grant is not None:
        body["step_up_grant"] = grant
    return body


@dataclass
class Stack:
    env: Any
    client: Any
    local_token: str
    entra_token: str
    issuer: FakeIssuer
    sql: Callable[..., list[dict[str, Any]]]

    def rows(self, kind: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT kind, token_sha256, principal_id, expires_at, used_at FROM mail_step_up"
        rows = self.sql(self.env.db_url, query + " ORDER BY created_at, id")
        return [r for r in rows if kind is None or r["kind"] == kind]

    async def start(self, token: str | None = None) -> Any:
        return await self.client.post(
            "/api/v1/identity/settings/mail/step-up/start",
            headers=bearer(token or self.entra_token),
        )

    async def nonce(self) -> str:
        response = await self.start()
        assert response.status_code == 200, response.text
        return str(response.json()["nonce"])

    def id_token(self, nonce: Any, *, auth_time: Any = "fresh", **mint: Any) -> str:
        """An ID token of a sign-in: no ``scp``, the nonce and (unless ``auth_time=None``) a fresh
        ``auth_time``."""
        extra: dict[str, Any] = {"nonce": nonce}
        if auth_time == "fresh":
            extra["auth_time"] = int(time.time()) - 10
        elif auth_time is not None:
            extra["auth_time"] = auth_time
        oid = mint.pop("oid", OID)
        return self.issuer.mint_entra(oid, scp=None, extra_claims=extra, **mint)

    async def verify(self, id_token: str, token: str | None = None) -> Any:
        return await self.client.post(
            "/api/v1/identity/settings/mail/step-up",
            json={"id_token": id_token},
            headers=bearer(token or self.entra_token),
        )

    async def grant(self) -> str:
        response = await self.verify(self.id_token(await self.nonce()))
        assert response.status_code == 200, response.text
        return str(response.json()["grant"])

    async def put(self, body: dict[str, Any], etag: str, token: str | None = None) -> Any:
        return await self.client.put(
            "/api/v1/identity/settings/mail",
            json=body,
            headers=bearer(token or self.entra_token, **{"If-Match": etag}),
        )

    def events(self) -> list[dict[str, Any]]:
        return self.sql(
            self.env.db_url,
            "SELECT action, before, after FROM outbox WHERE action LIKE 'settings.%%' ORDER BY id",
        )


def make_entra_admin(sql: Callable[..., Any], db_url: str, oid: str) -> None:
    sql(
        db_url,
        "INSERT INTO entra_registrations (kind, tenant_id, object_id, owner_folder_id,"
        " display_name, is_active, directly_registered, created_by, updated_by)"
        " VALUES ('user', %s, %s, NULL, 'Entra admin', true, true, 'test', 'test')",
        ENTRA_TENANT_ID,
        oid,
    )
    root = sql(db_url, "SELECT id FROM folder WHERE kind = 'root'")[0]["id"]
    sql(
        db_url,
        "INSERT INTO role_assignments (folder_id, principal_type, principal_id, role,"
        " created_by, updated_by) VALUES (%s, 'user', %s, 'global_admin', 'test', 'test')",
        root,
        f"entra:{ENTRA_TENANT_ID}:{oid}",
    )


@pytest.fixture
async def stack(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: Callable[[Any, Any], Awaitable[str]],
    sql: Callable[..., list[dict[str, Any]]],
    tmp_path: Path,
    mail_keypair: Callable[[Path], Any],
    mail_about: Any,
    fake_issuer: FakeIssuer,
) -> AsyncIterator[Stack]:
    keys = mail_keypair(tmp_path)
    mail_about.serve([keys.kid])
    env = make_identity(mail_secret_public_key_file=keys.public_path)
    async with asgi_client(env.app) as client:
        env.directory.add_principal("user", OID, tenant_id=ENTRA_TENANT_ID)
        env.directory.add_principal("user", OTHER_OID, tenant_id=ENTRA_TENANT_ID)
        make_entra_admin(sql, env.db_url, OID)
        make_entra_admin(sql, env.db_url, OTHER_OID)
        yield Stack(
            env,
            client,
            await admin_token(client, env),
            fake_issuer.mint_entra(OID),
            fake_issuer,
            sql,
        )


# --- starting a step-up -----------------------------------------------------------------------


async def test_tracer_an_entra_admin_changes_mail_after_a_fresh_microsoft_sign_in(
    stack: Stack,
) -> None:
    started = await stack.start()
    assert started.status_code == 200, started.text
    nonce = started.json()["nonce"]
    assert 295 <= _seconds_left(stack, "nonce") <= 300

    verified = await stack.verify(stack.id_token(nonce))
    assert verified.status_code == 200, verified.text
    grant = verified.json()["grant"]
    assert 595 <= _seconds_left(stack, "grant") <= 600
    assert stack.rows("nonce")[0]["used_at"] is not None

    saved = await stack.put(save_body(SMTP, grant), '"mail-r0"')
    assert saved.status_code == 200, saved.text
    assert saved.json()["mail"]["secrets"]["smtp_password"] == "set"
    spent = stack.rows("grant")[0]
    assert spent["used_at"] is not None  # consumed by the save that committed
    assert [e["action"] for e in stack.events()] == ["settings.updated"]


def _seconds_left(stack: Stack, kind: str) -> float:
    row = stack.sql(
        stack.env.db_url,
        "SELECT extract(epoch FROM expires_at - now()) AS left FROM mail_step_up"
        " WHERE kind = %s ORDER BY created_at DESC, id DESC LIMIT 1",
        kind,
    )[0]
    return float(row["left"])


async def test_only_an_entra_admin_can_start_a_step_up(
    stack: Stack, create_pat: Callable[..., Awaitable[dict[str, Any]]]
) -> None:
    local = await stack.start(stack.local_token)
    assert local.status_code == 403
    assert slug(local) == "step-up-unavailable"
    pat = await create_pat(stack.client, stack.local_token)
    by_pat = await stack.start(pat["token"])
    assert by_pat.status_code == 403
    assert slug(by_pat) == "interactive-session-required"
    assert stack.rows() == []


async def test_a_non_admin_cannot_use_the_step_up_routes(stack: Stack) -> None:
    token = stack.issuer.mint("fake-reader")
    assert (await stack.start(token)).status_code == 403
    assert (await stack.verify("x", token)).status_code == 403
    assert stack.rows() == []


async def test_a_step_up_row_holds_only_a_digest_and_no_token_reaches_logs_or_events(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    nonce = await stack.nonce()
    id_token = stack.id_token(nonce)
    grant = (await stack.verify(id_token)).json()["grant"]
    assert (await stack.put(save_body(SMTP, grant), '"mail-r0"')).status_code == 200
    # a refused attempt too
    refused = await stack.verify(id_token)
    assert refused.status_code == 403
    for row in stack.rows():
        assert len(row["token_sha256"]) == 32
    digests = {bytes(r["token_sha256"]) for r in stack.rows()}
    assert hashlib.sha256(nonce.encode()).digest() in digests
    assert hashlib.sha256(grant.encode()).digest() in digests
    secrets_ = (nonce, grant, id_token, id_token.split(".")[2])
    haystack = json.dumps(stack.events(), default=str) + caplog.text + refused.text
    haystack += json.dumps(stack.sql(stack.env.db_url, "SELECT * FROM mail_step_up"), default=str)
    for secret in secrets_:
        assert secret not in haystack
        assert base64.urlsafe_b64encode(secret.encode()).decode() not in haystack


async def test_starting_again_keeps_at_most_five_open_nonces_and_drops_expired_rows(
    stack: Stack,
) -> None:
    first = await stack.nonce()
    for _ in range(6):
        await stack.nonce()
    assert len(stack.rows("nonce")) == 5
    assert hashlib.sha256(first.encode()).digest() not in {
        bytes(r["token_sha256"]) for r in stack.rows()
    }
    stack.sql(stack.env.db_url, "UPDATE mail_step_up SET expires_at = now() - interval '1 minute'")
    await stack.nonce()
    assert len(stack.rows("nonce")) == 1


# --- verifying the ID token -------------------------------------------------------------------


async def test_a_missing_auth_time_is_step_up_unavailable_and_spends_the_nonce(
    stack: Stack,
) -> None:
    nonce = await stack.nonce()
    refused = await stack.verify(stack.id_token(nonce, auth_time=None))
    assert refused.status_code == 403
    assert slug(refused) == "step-up-unavailable"
    assert stack.rows("nonce")[0]["used_at"] is not None
    assert stack.rows("grant") == []


async def test_an_old_auth_time_is_step_up_invalid(stack: Stack) -> None:
    nonce = await stack.nonce()
    old = stack.id_token(nonce, auth_time=int(time.time()) - 301)
    refused = await stack.verify(old)
    assert refused.status_code == 403
    assert slug(refused) == "step-up-invalid"
    assert stack.rows("grant") == []


async def test_a_future_or_malformed_auth_time_is_step_up_invalid(stack: Stack) -> None:
    for value in (int(time.time()) + 3600, "yesterday", True):
        nonce = await stack.nonce()
        refused = await stack.verify(stack.id_token(nonce, auth_time=value))
        assert refused.status_code == 403
        assert slug(refused) == "step-up-invalid"


async def test_the_auth_age_limit_is_a_setting(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: Callable[[Any, Any], Awaitable[str]],
    sql: Callable[..., list[dict[str, Any]]],
    tmp_path: Path,
    mail_keypair: Callable[[Path], Any],
    mail_about: Any,
    fake_issuer: FakeIssuer,
) -> None:
    keys = mail_keypair(tmp_path)
    mail_about.serve([keys.kid])
    env = make_identity(
        mail_secret_public_key_file=keys.public_path, mail_step_up_max_auth_age_s=60
    )
    async with asgi_client(env.app) as client:
        env.directory.add_principal("user", OID, tenant_id=ENTRA_TENANT_ID)
        make_entra_admin(sql, env.db_url, OID)
        stack = Stack(
            env,
            client,
            await admin_token(client, env),
            fake_issuer.mint_entra(OID),
            fake_issuer,
            sql,
        )
        nonce = await stack.nonce()
        stale = stack.id_token(nonce, auth_time=int(time.time()) - 120)
        assert slug(await stack.verify(stale)) == "step-up-invalid"
        fresh = stack.id_token(await stack.nonce(), auth_time=int(time.time()))
        assert (await stack.verify(fresh)).status_code == 200


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "someone-elses-app"},
        {"iss": "https://login.microsoftonline.com/ffffffff-ffff-4fff-8fff-ffffffffffff/v2.0"},
        {"tid": "ffffffff-ffff-4fff-8fff-ffffffffffff"},
        {"oid": OTHER_OID},
        {"exp_delta_s": -600},
        {"drop_claims": ("nonce",)},
        {"drop_claims": ("oid",)},
        {"drop_claims": ("iat",)},
    ],
    ids=["aud", "iss", "tid", "other-oid", "expired", "no-nonce", "no-oid", "no-iat"],
)
async def test_an_id_token_that_fails_a_check_is_step_up_invalid_never_401(
    stack: Stack, overrides: dict[str, Any]
) -> None:
    nonce = await stack.nonce()
    refused = await stack.verify(stack.id_token(nonce, **overrides))
    assert refused.status_code == 403, refused.text
    assert slug(refused) == "step-up-invalid"
    assert stack.rows("grant") == []


async def test_a_token_for_another_user_spends_the_callers_nonce(stack: Stack) -> None:
    nonce = await stack.nonce()
    refused = await stack.verify(stack.id_token(nonce, oid=OTHER_OID))
    assert slug(refused) == "step-up-invalid"
    assert stack.rows("nonce")[0]["used_at"] is not None  # the attempt found it
    retry = await stack.verify(stack.id_token(nonce))
    assert slug(retry) == "step-up-invalid"  # and it cannot be reused


async def test_an_attempt_that_fails_before_the_nonce_is_read_leaves_it_usable(
    stack: Stack,
) -> None:
    nonce = await stack.nonce()
    assert slug(await stack.verify(stack.id_token(nonce, aud="other"))) == "step-up-invalid"
    assert stack.rows("nonce")[0]["used_at"] is None
    assert (await stack.verify(stack.id_token(nonce))).status_code == 200


async def test_an_empty_id_token_is_step_up_invalid_and_leaves_the_nonce_usable(
    stack: Stack,
) -> None:
    nonce = await stack.nonce()
    refused = await stack.verify("")
    assert refused.status_code == 403, refused.text
    assert slug(refused) == "step-up-invalid"
    assert stack.rows("nonce")[0]["used_at"] is None
    assert (await stack.verify(stack.id_token(nonce))).status_code == 200


async def test_a_nonce_claim_that_is_not_a_string_is_step_up_invalid(stack: Stack) -> None:
    await stack.nonce()
    refused = await stack.verify(stack.id_token(12345))
    assert refused.status_code == 403, refused.text
    assert slug(refused) == "step-up-invalid"
    assert stack.rows("grant") == []


async def test_a_key_outage_at_the_issuer_is_503_and_leaves_the_nonce_usable(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    nonce = await stack.nonce()
    token = stack.id_token(nonce)

    async def down(self: TokenVerifier, cfg: Any, kid: str) -> Any:
        raise JwksUnavailableError("the issuer's keys cannot be fetched")

    with monkeypatch.context() as outage:
        outage.setattr(TokenVerifier, "signing_key", down)
        unavailable = await stack.verify(token)
    assert unavailable.status_code == 503, unavailable.text
    assert slug(unavailable) == "service-unavailable"
    assert stack.rows("nonce")[0]["used_at"] is None
    assert (await stack.verify(token)).status_code == 200


async def test_a_nonce_works_once_and_not_for_another_principal_or_after_expiry(
    stack: Stack,
) -> None:
    nonce = await stack.nonce()
    assert (await stack.verify(stack.id_token(nonce))).status_code == 200
    again = await stack.verify(stack.id_token(nonce))
    assert slug(again) == "step-up-invalid"

    mine = await stack.nonce()
    other = stack.issuer.mint_entra(OTHER_OID)
    stolen = await stack.verify(stack.id_token(mine, oid=OTHER_OID), other)
    assert slug(stolen) == "step-up-invalid"  # a nonce is bound to the principal that started it

    late = await stack.nonce()
    stack.sql(
        stack.env.db_url,
        "UPDATE mail_step_up SET expires_at = now() - interval '1 second' WHERE used_at IS NULL",
    )
    assert slug(await stack.verify(stack.id_token(late))) == "step-up-invalid"


async def test_an_unknown_nonce_is_refused(stack: Stack) -> None:
    refused = await stack.verify(stack.id_token("never-issued"))
    assert refused.status_code == 403
    assert slug(refused) == "step-up-invalid"


async def test_a_forged_or_confused_token_is_refused(stack: Stack) -> None:
    nonce = await stack.nonce()
    good = stack.id_token(nonce)
    head, body, signature = good.split(".")
    flipped = signature[:-4] + ("AAAA" if not signature.endswith("AAAA") else "BBBB")
    claims = jwt.decode(good, options={"verify_signature": False})
    forgeries = {
        "tampered signature": f"{head}.{body}.{flipped}",
        "alg none": jwt.encode(claims, "", algorithm="none", headers={"kid": stack.issuer.kid}),
        "hs256": jwt.encode(claims, "x" * 32, algorithm="HS256", headers={"kid": stack.issuer.kid}),
        "unknown kid": jwt.encode(
            claims, "x" * 32, algorithm="HS256", headers={"kid": "no-such-key"}
        ),
        "not a jwt": "not-a-token",
    }
    for label, token in forgeries.items():
        refused = await stack.verify(token)
        assert refused.status_code == 403, label
        assert slug(refused) == "step-up-invalid", label
    oversized = await stack.verify("a" * 9000)
    assert oversized.status_code == 422  # the body schema caps the token length
    assert stack.rows("nonce")[0]["used_at"] is None  # none of them found the nonce
    assert (await stack.verify(good)).status_code == 200


async def test_an_access_token_is_not_a_sign_in(stack: Stack) -> None:
    nonce = await stack.nonce()
    access = stack.issuer.mint_entra(
        OID, scp="access_as_user", extra_claims={"nonce": nonce, "auth_time": int(time.time())}
    )
    refused = await stack.verify(access)
    assert refused.status_code == 403
    assert slug(refused) == "step-up-invalid"
    assert stack.rows("grant") == []


async def test_a_local_admin_cannot_verify_a_step_up(stack: Stack) -> None:
    refused = await stack.verify("x", stack.local_token)
    assert refused.status_code == 403
    assert slug(refused) == "step-up-unavailable"


async def test_the_audience_can_be_set_for_a_separate_sign_in_app(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: Callable[[Any, Any], Awaitable[str]],
    sql: Callable[..., list[dict[str, Any]]],
    tmp_path: Path,
    mail_keypair: Callable[[Path], Any],
    mail_about: Any,
    fake_issuer: FakeIssuer,
) -> None:
    keys = mail_keypair(tmp_path)
    mail_about.serve([keys.kid])
    env = make_identity(
        mail_secret_public_key_file=keys.public_path, mail_step_up_audiences=["spa-client-id"]
    )
    async with asgi_client(env.app) as client:
        env.directory.add_principal("user", OID, tenant_id=ENTRA_TENANT_ID)
        make_entra_admin(sql, env.db_url, OID)
        stack = Stack(
            env,
            client,
            await admin_token(client, env),
            fake_issuer.mint_entra(OID),
            fake_issuer,
            sql,
        )
        wrong = stack.id_token(await stack.nonce(), aud=ENTRA_AUDIENCE)
        assert slug(await stack.verify(wrong)) == "step-up-invalid"
        right = stack.id_token(await stack.nonce(), aud="spa-client-id")
        assert (await stack.verify(right)).status_code == 200


# --- spending the grant in a save --------------------------------------------------------------


async def test_a_grant_works_for_one_save_only(stack: Stack) -> None:
    grant = await stack.grant()
    assert (await stack.put(save_body(SMTP, grant), '"mail-r0"')).status_code == 200
    again = await stack.put(save_body(OTHER_HOST, grant), '"mail-r1"')
    assert again.status_code == 403
    assert slug(again) == "step-up-invalid"
    assert len(stack.events()) == 1


async def test_a_save_without_a_grant_asks_for_one_and_a_password_does_not_help(
    stack: Stack,
) -> None:
    refused = await stack.put(save_body(SMTP, None), '"mail-r0"')
    assert refused.status_code == 403
    assert slug(refused) == "step-up-required"
    body = save_body(SMTP, None)
    body["current_password"] = ADMIN_PASSWORD
    assert slug(await stack.put(body, '"mail-r0"')) == "step-up-required"
    assert stack.events() == []


async def test_a_refused_save_leaves_the_grant_usable(stack: Stack) -> None:
    grant = await stack.grant()
    stale = await stack.put(save_body(SMTP, grant), '"mail-r9"')
    assert stale.status_code == 412
    missing = await stack.put(save_body(SMTP, grant, password=None), '"mail-r0"')
    assert missing.status_code == 422
    assert slug(missing) == "mail-secret-required"
    assert stack.rows("grant")[0]["used_at"] is None
    assert (await stack.put(save_body(SMTP, grant), '"mail-r0"')).status_code == 200


async def test_a_grant_spent_in_a_rolled_back_transaction_stays_unspent(stack: Stack) -> None:
    from dc_auth.principal import Principal
    from dc_identity.stepup import consume_grant

    grant = await stack.grant()
    principal = Principal(
        id=f"entra:{ENTRA_TENANT_ID}:{OID}",
        type="user",
        display="Entra admin",
        issuer=stack.issuer.entra_issuer,
        subject=OID,
        via="jwt",
    )
    factory = stack.env.app.state.session_factory
    async with factory() as session:
        await consume_grant(session, principal, grant)
        await session.rollback()
    assert stack.rows("grant")[0]["used_at"] is None
    async with factory() as session:
        await consume_grant(session, principal, grant)
        await session.commit()
    assert stack.rows("grant")[0]["used_at"] is not None


async def test_an_expired_grant_or_another_admins_grant_is_refused(stack: Stack) -> None:
    grant = await stack.grant()
    other = stack.issuer.mint_entra(OTHER_OID)
    foreign = await stack.put(save_body(SMTP, grant), '"mail-r0"', token=other)
    assert slug(foreign) == "step-up-invalid"
    stack.sql(stack.env.db_url, "UPDATE mail_step_up SET expires_at = now() - interval '1 second'")
    expired = await stack.put(save_body(SMTP, grant), '"mail-r0"')
    assert expired.status_code == 403
    assert slug(expired) == "step-up-invalid"
    assert stack.events() == []


async def test_an_invented_grant_is_refused(stack: Stack) -> None:
    refused = await stack.put(save_body(SMTP, "made-up-grant-value"), '"mail-r0"')
    assert refused.status_code == 403
    assert slug(refused) == "step-up-invalid"


async def test_a_nonce_is_not_a_grant(stack: Stack) -> None:
    nonce = await stack.nonce()
    refused = await stack.put(save_body(SMTP, nonce), '"mail-r0"')
    assert slug(refused) == "step-up-invalid"
    assert stack.rows("nonce")[0]["used_at"] is None


async def test_an_expiry_only_save_and_a_reset_need_no_grant(stack: Stack) -> None:
    graph: dict[str, Any] = {
        "provider": "graph",
        "graph": {
            "tenant_id": "11111111-1111-4111-8111-111111111111",
            "client_id": "22222222-2222-4222-8222-222222222222",
            "mailbox": "noreply@example.com",
        },
    }
    grant = await stack.grant()
    body: dict[str, Any] = {
        "values": graph,
        "secrets": {"graph_client_secret": "graph-client-secret-canary-0123456789"},
        "step_up_grant": grant,
    }
    assert (await stack.put(body, '"mail-r0"')).status_code == 200
    dated = {"provider": "graph", "graph": {**graph["graph"], "secret_expires_at": "2027-06-30"}}
    saved = await stack.put({"values": dated, "secrets": {}}, '"mail-r1"')
    assert saved.status_code == 200, saved.text
    reset = await stack.client.delete(
        "/api/v1/identity/settings/mail",
        headers=bearer(stack.entra_token, **{"If-Match": '"mail-r2"'}),
    )
    assert reset.status_code == 200, reset.text


async def test_a_local_admin_keeps_the_password_step_up_and_a_grant_is_not_needed(
    stack: Stack,
) -> None:
    body = save_body(SMTP, None)
    body["current_password"] = ADMIN_PASSWORD
    saved = await stack.put(body, '"mail-r0"', token=stack.local_token)
    assert saved.status_code == 200, saved.text
    without = await stack.put(save_body(OTHER_HOST, None), '"mail-r1"', token=stack.local_token)
    assert slug(without) == "step-up-required"
