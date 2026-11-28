"""Admin-managed outgoing mail in identity: save, seal, store, internal pull, open, reset.

Phase 17. The tracer is the first test: an admin saves an SMTP setup with a password, identity
stores only ciphertext, the internal route hands the setup and envelope back and the mail private
key opens it to the same password. The mail private key never exists in identity's configuration:
the tests keep it only to play the mail service's side.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_auth.testing import ENTRA_TENANT_ID
from dc_core.secret_box import SecretUnreadable, destination_of, kid_of, open_secret

pytestmark = pytest.mark.integration

ADMIN_PASSWORD = "an admin password of 30 chars!"  # noqa: S105 - the fixture admin's test password
MAIL = "/api/v1/identity/settings/mail"
INTERNAL_MAIL = "/internal/v1/settings/mail"
SMTP_PASSWORD = "correct horse battery staple"  # noqa: S105 - a test value
SMTP_VALUES: dict[str, Any] = {
    "provider": "smtp",
    "smtp": {"host": "smtp.example.com", "port": 587, "tls": "starttls", "username": "mailer"},
}


def bearer(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def save_body(
    values: dict[str, Any] = SMTP_VALUES,
    *,
    password: str | None = SMTP_PASSWORD,
    current: str | None = ADMIN_PASSWORD,
) -> dict[str, Any]:
    body: dict[str, Any] = {"values": values, "secrets": {}}
    if password is not None:
        body["secrets"]["smtp_password"] = password
    if current is not None:
        body["current_password"] = current
    return body


async def test_tracer_a_saved_smtp_setup_is_stored_sealed_and_pulled_back_openable(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: Callable[[Any, Any], Awaitable[str]],
    sql: Callable[..., list[dict[str, Any]]],
    tmp_path: Path,
    mail_keypair: Callable[[Path], Any],
    mail_about: Any,
) -> None:
    keys = mail_keypair(tmp_path)
    private = keys.private
    mail_about.serve([keys.kid])
    env = make_identity(mail_secret_public_key_file=keys.public_path)
    async with asgi_client(env.app) as client:
        token = await admin_token(client, env)

        saved = await client.put(
            MAIL, json=save_body(), headers=bearer(token, **{"If-Match": '"mail-r0"'})
        )
        assert saved.status_code == 200, saved.text
        assert saved.headers["etag"] == '"mail-r1"'
        assert saved.json()["mail"]["secrets"] == {
            "smtp_password": "set",
            "graph_client_secret": "not-set",
        }
        assert SMTP_PASSWORD not in saved.text

        stored = sql(env.db_url, "SELECT section, name, envelope, generation FROM platform_secret")
        assert [(r["section"], r["name"], r["generation"]) for r in stored] == [
            ("mail", "smtp_password", 1)
        ]
        assert SMTP_PASSWORD not in str(stored)
        assert len(base64.b64decode(stored[0]["envelope"]["ct"])) == 384

        pulled = await client.get(INTERNAL_MAIL, headers=bearer(token))
        assert pulled.status_code == 200, pulled.text
        assert pulled.headers["etag"] == '"mail-r1"'
        body = pulled.json()
        assert body["provider"] == "smtp"
        assert body["revision"] == 1
        assert SMTP_PASSWORD not in pulled.text
        opened = open_secret(
            {body["secret"]["kid"]: private},
            "smtp_password",
            body["secret"],
            destination_of("smtp", body["smtp"]),
        )
        assert opened == SMTP_PASSWORD

        cleared = await client.delete(MAIL, headers=bearer(token, **{"If-Match": '"mail-r1"'}))
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["mail"]["secrets"] == {
            "smtp_password": "not-set",
            "graph_client_secret": "not-set",
        }
        after = await client.get(INTERNAL_MAIL, headers=bearer(token))
        assert after.status_code == 200
        assert after.json()["provider"] is None
        assert after.json()["secret"] is None
        assert sql(env.db_url, "SELECT 1 FROM platform_secret") == []


# --- the rest of the contract ---------------------------------------------------------------------

GRAPH_VALUES: dict[str, Any] = {
    "provider": "graph",
    "graph": {
        "tenant_id": "11111111-1111-4111-8111-111111111111",
        "client_id": "22222222-2222-4222-8222-222222222222",
        "mailbox": "noreply@example.com",
    },
}
GRAPH_SECRET = "graph-client-secret-canary-0123456789"  # noqa: S105 - a test value


@dataclass
class Mail:
    env: Any
    client: Any
    token: str
    private: rsa.RSAPrivateKey
    sql: Callable[..., list[dict[str, Any]]]
    tmp_path: Path
    about: Any

    async def put(self, body: dict[str, Any], etag: str | None, *, token: str | None = None) -> Any:
        extra = {} if etag is None else {"If-Match": etag}
        return await self.client.put(MAIL, json=body, headers=bearer(token or self.token, **extra))

    async def delete(self, etag: str | None) -> Any:
        extra = {} if etag is None else {"If-Match": etag}
        return await self.client.delete(MAIL, headers=bearer(self.token, **extra))

    async def pull(self, **headers: str) -> Any:
        return await self.client.get(INTERNAL_MAIL, headers=bearer(self.token, **headers))

    def events(self) -> list[dict[str, Any]]:
        return self.sql(
            self.env.db_url,
            "SELECT action, aggregate_id, before, after FROM outbox "
            "WHERE action LIKE 'settings.%%' ORDER BY id",
        )

    def secrets(self) -> list[dict[str, Any]]:
        return self.sql(
            self.env.db_url, "SELECT name, generation FROM platform_secret ORDER BY name"
        )

    def opens(self, pulled: Any, slot: str, provider: str) -> str:
        body = pulled.json()
        return open_secret(
            {body["secret"]["kid"]: self.private},
            slot,
            body["secret"],
            destination_of(provider, body[provider]),
        )


@pytest.fixture
async def mail(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: Callable[[Any, Any], Awaitable[str]],
    sql: Callable[..., list[dict[str, Any]]],
    tmp_path: Path,
    mail_keypair: Callable[[Path], Any],
    mail_about: Any,
) -> AsyncIterator[Mail]:
    keys = mail_keypair(tmp_path)
    mail_about.serve([keys.kid])
    env = make_identity(mail_secret_public_key_file=keys.public_path)
    async with asgi_client(env.app) as client:
        yield Mail(
            env, client, await admin_token(client, env), keys.private, sql, tmp_path, mail_about
        )


def problem_slug(response: Any) -> str:
    return str(response.json()["type"]).rsplit(":", 1)[-1]


async def test_the_internal_pull_answers_304_for_a_matching_etag(mail: Mail) -> None:
    empty = await mail.pull()
    assert empty.status_code == 200
    assert empty.headers["etag"] == '"mail-r0"'
    assert empty.json() == {
        "revision": 0,
        "provider": None,
        "smtp": None,
        "graph": None,
        "secret": None,
    }
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    for header in ('"mail-r1"', 'W/"mail-r1"', '"mail-r0", "mail-r1"', "*"):
        matched = await mail.pull(**{"If-None-Match": header})
        assert matched.status_code == 304, header
        assert matched.content == b""
        assert matched.headers["etag"] == '"mail-r1"'
    for header in ('"mail-r0"', "mail-r1", ""):
        assert (await mail.pull(**{"If-None-Match": header})).status_code == 200, header


async def test_a_missing_or_wrong_own_password_is_403_and_counts_on_the_login_throttle(
    mail: Mail,
) -> None:
    missing = await mail.put(save_body(current=None), '"mail-r0"')
    assert missing.status_code == 403
    assert problem_slug(missing) == "step-up-required"
    assert mail.sql(mail.env.db_url, "SELECT 1 FROM login_throttle") == []

    wrong = await mail.put(save_body(current="not the admin password"), '"mail-r0"')
    assert wrong.status_code == 403
    assert problem_slug(wrong) == "step-up-invalid"
    assert "not the admin password" not in wrong.text
    counted = mail.sql(mail.env.db_url, "SELECT key, failures FROM login_throttle ORDER BY key")
    assert [row["key"] for row in counted] == ["acct:admin", "ip:127.0.0.1"]
    assert [row["failures"] for row in counted] == [1, 1]
    assert mail.secrets() == []
    assert mail.events() == []

    ok = await mail.put(save_body(), '"mail-r0"')
    assert ok.status_code == 200
    account = mail.sql(
        mail.env.db_url, "SELECT failures FROM login_throttle WHERE key = 'acct:admin'"
    )
    assert account == [] or account[0]["failures"] == 0


async def test_repeated_wrong_passwords_lock_the_account_with_429(mail: Mail) -> None:
    for _ in range(5):
        wrong = await mail.put(save_body(current="wrong password"), '"mail-r0"')
        assert wrong.status_code == 403
    locked = await mail.put(save_body(), '"mail-r0"')
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) > 0
    assert mail.secrets() == []


async def test_a_save_stores_only_ciphertext_audits_state_and_leaks_nothing(mail: Mail) -> None:
    saved = await mail.put(save_body(), '"mail-r0"')
    assert saved.status_code == 200
    assert saved.json()["etag"] == '"mail-r1"'
    section = mail.sql(mail.env.db_url, "SELECT value, revision FROM platform_setting")
    assert section[0]["revision"] == 1
    assert section[0]["value"]["smtp"]["host"] == "smtp.example.com"
    events = mail.events()
    assert len(events) == 1
    assert events[0]["action"] == "settings.updated"
    assert events[0]["aggregate_id"] == "mail"
    assert events[0]["before"]["mail_secrets"]["smtp_password"] == {"set": False, "generation": 0}
    assert events[0]["after"]["mail_secrets"]["smtp_password"] == {"set": True, "generation": 1}
    assert events[0]["after"]["mail"]["smtp"]["username"] == "mailer"
    envelope = mail.sql(mail.env.db_url, "SELECT envelope FROM platform_secret")[0]["envelope"]
    everything = json.dumps(
        [
            mail.sql(mail.env.db_url, "SELECT * FROM outbox"),
            mail.sql(mail.env.db_url, "SELECT value FROM platform_setting"),
        ],
        default=str,
    )
    assert SMTP_PASSWORD not in everything
    assert envelope["ct"] not in everything
    pulled = await mail.pull()
    assert mail.opens(pulled, "smtp_password", "smtp") == SMTP_PASSWORD
    listed = await mail.client.get("/api/v1/identity/settings", headers=bearer(mail.token))
    assert listed.status_code == 200
    assert SMTP_PASSWORD not in listed.text
    assert envelope["ct"] not in listed.text


async def test_the_envelope_is_bound_to_its_destination(mail: Mail) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    # Someone with database access repoints the stored destination: the envelope no longer opens.
    mail.sql(
        mail.env.db_url,
        "UPDATE platform_setting SET value = jsonb_set(value, '{smtp,host}', %s::jsonb)",
        '"evil.example.net"',
    )
    pulled = await mail.pull()
    assert pulled.json()["smtp"]["host"] == "evil.example.net"
    with pytest.raises(SecretUnreadable):
        mail.opens(pulled, "smtp_password", "smtp")


async def test_a_destination_change_needs_a_new_secret_and_nothing_is_written_without_it(
    mail: Mail,
) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    moved = {**SMTP_VALUES, "smtp": {**SMTP_VALUES["smtp"], "port": 465, "tls": "implicit"}}
    refused = await mail.put(save_body(moved, password=None), '"mail-r1"')
    assert refused.status_code == 422
    assert problem_slug(refused) == "mail-secret-required"
    assert refused.json()["errors"][0]["pointer"] == "/secrets/smtp_password"
    assert len(mail.events()) == 1
    saved = await mail.put(save_body(moved, password="another password 123"), '"mail-r1"')
    assert saved.status_code == 200
    assert saved.json()["revision"] == 2
    assert mail.opens(await mail.pull(), "smtp_password", "smtp") == "another password 123"
    assert mail.secrets() == [{"name": "smtp_password", "generation": 2}]


async def test_a_same_destination_save_with_a_new_secret_rotates_it(mail: Mail) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    rotated = await mail.put(save_body(password="rotated password 456"), '"mail-r1"')
    assert rotated.status_code == 200
    assert mail.secrets() == [{"name": "smtp_password", "generation": 2}]
    assert mail.opens(await mail.pull(), "smtp_password", "smtp") == "rotated password 456"
    assert mail.events()[-1]["after"]["mail_secrets"]["smtp_password"]["generation"] == 2


async def test_saving_the_same_values_again_writes_nothing_and_needs_no_password(
    mail: Mail,
) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    again = await mail.put(save_body(password=None, current=None), '"mail-r1"')
    assert again.status_code == 200
    assert again.json()["revision"] == 1
    assert again.json()["mail"]["secrets"]["smtp_password"] == "set"
    assert len(mail.events()) == 1
    # Clearing the provider is a destination change: it needs the password, and it drops the secret.
    clearing = {"values": {"provider": None}, "secrets": {}}
    unconfirmed = await mail.put(clearing, '"mail-r1"')
    assert unconfirmed.status_code == 403
    assert problem_slug(unconfirmed) == "step-up-required"
    cleared = await mail.put({**clearing, "current_password": ADMIN_PASSWORD}, '"mail-r1"')
    assert cleared.status_code == 200
    assert cleared.json()["revision"] == 2
    assert cleared.json()["mail"]["secrets"]["smtp_password"] == "not-set"
    assert mail.secrets() == []
    assert (await mail.pull()).json()["provider"] is None


async def test_switching_provider_seals_the_new_secret_and_drops_the_old_one(mail: Mail) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    graph = {"values": GRAPH_VALUES, "secrets": {"graph_client_secret": GRAPH_SECRET}}
    switched = await mail.put({**graph, "current_password": ADMIN_PASSWORD}, '"mail-r1"')
    assert switched.status_code == 200, switched.text
    assert switched.json()["mail"]["secrets"] == {
        "smtp_password": "not-set",
        "graph_client_secret": "set",
    }
    assert mail.secrets() == [{"name": "graph_client_secret", "generation": 1}]
    pulled = await mail.pull()
    assert pulled.json()["provider"] == "graph"
    assert pulled.json()["smtp"] is None
    assert mail.opens(pulled, "graph_client_secret", "graph") == GRAPH_SECRET

    # An expiry-only edit changes no bound field: no new secret and no password.
    dated = {
        "provider": "graph",
        "graph": {**GRAPH_VALUES["graph"], "secret_expires_at": "2027-06-30"},
    }
    saved = await mail.put({"values": dated, "secrets": {}}, '"mail-r2"')
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 3
    assert mail.secrets() == [{"name": "graph_client_secret", "generation": 1}]

    back = await mail.put({"values": SMTP_VALUES, "secrets": {}}, '"mail-r3"')
    assert back.status_code == 422
    assert problem_slug(back) == "mail-secret-required"


async def test_a_secret_for_the_other_provider_is_refused(mail: Mail) -> None:
    body = save_body()
    body["secrets"]["graph_client_secret"] = GRAPH_SECRET
    refused = await mail.put(body, '"mail-r0"')
    assert refused.status_code == 422
    assert refused.json()["errors"][0]["pointer"] == "/secrets/graph_client_secret"
    assert GRAPH_SECRET not in refused.text
    assert mail.secrets() == []


async def test_a_secret_over_256_bytes_or_empty_is_refused_with_a_fixed_message(
    mail: Mail,
) -> None:
    exact = "é" * 128
    assert (await mail.put(save_body(password=exact), '"mail-r0"')).status_code == 200
    too_long = exact + "a"
    refused = await mail.put(save_body(password=too_long), '"mail-r1"')
    assert refused.status_code == 422
    assert refused.json()["errors"][0]["detail"] == "A secret is at most 256 bytes long."
    assert too_long not in refused.text
    empty = await mail.put(save_body(password=""), '"mail-r1"')
    assert empty.status_code == 422
    assert problem_slug(empty) == "mail-secret-required"
    assert (
        mail.sql(mail.env.db_url, "SELECT failures FROM login_throttle") == []
    )  # no password check


async def test_an_invalid_value_is_422_and_never_echoes_the_input(mail: Mail) -> None:
    body = save_body({"provider": "smtp", "smtp": {**SMTP_VALUES["smtp"], "host": "bad host!"}})
    refused = await mail.put(body, '"mail-r0"')
    assert refused.status_code == 422
    assert "bad host!" not in refused.text
    assert SMTP_PASSWORD not in refused.text
    unencrypted = {"provider": "smtp", "smtp": {**SMTP_VALUES["smtp"], "tls": "none"}}
    assert (await mail.put(save_body(unencrypted), '"mail-r0"')).status_code == 422
    missing_target = {"provider": "graph"}
    assert (await mail.put(save_body(missing_target), '"mail-r0"')).status_code == 422
    assert mail.secrets() == []


async def test_if_match_is_required_and_checked(mail: Mail) -> None:
    assert (await mail.put(save_body(), None)).status_code == 428
    assert (await mail.put(save_body(), '"mail-r9"')).status_code == 412
    assert (await mail.delete(None)).status_code == 428
    assert (await mail.delete('"mail-r9"')).status_code == 412
    assert mail.events() == []


async def test_reset_clears_the_setup_and_both_secrets_without_a_password(mail: Mail) -> None:
    noop = await mail.delete('"mail-r0"')
    assert noop.status_code == 200
    assert noop.json()["revision"] == 0
    assert mail.events() == []

    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    cleared = await mail.delete('"mail-r1"')
    assert cleared.status_code == 200
    assert cleared.json()["revision"] == 2
    assert cleared.headers["etag"] == '"mail-r2"'
    assert mail.secrets() == []
    assert mail.sql(mail.env.db_url, "SELECT value FROM platform_setting")[0]["value"] == {}
    last = mail.events()[-1]
    assert last["after"]["mail"]["provider"] is None
    assert last["after"]["mail_secrets"]["smtp_password"] == {"set": False, "generation": 0}
    assert (await mail.pull()).json()["provider"] is None
    again = await mail.delete('"mail-r2"')
    assert again.json()["revision"] == 2
    assert len(mail.events()) == 2


async def test_a_public_key_file_that_holds_a_private_block_makes_a_save_503_only(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: Callable[[Any, Any], Awaitable[str]],
    tmp_path: Path,
    mail_keypair: Callable[[Path], Any],
    mail_about: Any,
) -> None:
    keys = mail_keypair(tmp_path)
    public_path, private = keys.public_path, keys.private
    mail_about.serve([keys.kid])
    public_path.write_bytes(
        public_path.read_bytes()
        + private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    env = make_identity(mail_secret_public_key_file=public_path)
    async with asgi_client(env.app) as client:
        token = await admin_token(client, env)
        refused = await client.put(
            MAIL, json=save_body(), headers=bearer(token, **{"If-Match": '"mail-r0"'})
        )
        assert refused.status_code == 503
        assert problem_slug(refused) == "secret-store-unavailable"
        assert "PRIVATE KEY" not in refused.text
        listed = await client.get("/api/v1/identity/settings", headers=bearer(token))
        assert listed.status_code == 200
        assert (await client.get(INTERNAL_MAIL, headers=bearer(token))).status_code == 200


async def test_a_missing_key_file_is_503_until_it_appears(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: Callable[[Any, Any], Awaitable[str]],
    tmp_path: Path,
    mail_keypair: Callable[[Path], Any],
    mail_about: Any,
) -> None:
    public_path = tmp_path / "later" / "mail_secret_public_key.pem"
    env = make_identity(mail_secret_public_key_file=public_path)
    async with asgi_client(env.app) as client:
        token = await admin_token(client, env)
        headers = bearer(token, **{"If-Match": '"mail-r0"'})
        assert (await client.put(MAIL, json=save_body(), headers=headers)).status_code == 503
        public_path.parent.mkdir()
        keys = mail_keypair(public_path.parent)
        assert keys.public_path == public_path
        mail_about.serve([keys.kid])
        assert (await client.put(MAIL, json=save_body(), headers=headers)).status_code == 200


async def test_only_a_global_admin_saves_and_the_pull_needs_mail_send(
    mail: Mail,
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
) -> None:
    anonymous = await mail.client.put(MAIL, json=save_body(), headers={"If-Match": '"mail-r0"'})
    assert anonymous.status_code == 401
    assert (await mail.client.delete(MAIL, headers={"If-Match": '"mail-r0"'})).status_code == 401
    assert (await mail.client.get(INTERNAL_MAIL)).status_code == 401

    user = await create_user(mail.client, mail.token, "mail-nobody")
    token = await login(mail.client, user.username, user.password)
    refused = await mail.put(save_body(), '"mail-r0"', token=token)
    assert refused.status_code == 403
    deleted = await mail.client.delete(MAIL, headers=bearer(token, **{"If-Match": '"mail-r0"'}))
    assert deleted.status_code == 403
    pulled = await mail.client.get(INTERNAL_MAIL, headers=bearer(token))
    assert pulled.status_code == 403
    assert mail.events() == []


async def test_an_admin_without_a_local_password_cannot_confirm_a_save(
    mail: Mail,
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
    grant_sql: Callable[..., None],
) -> None:
    root = mail.sql(mail.env.db_url, "SELECT id FROM folder WHERE kind = 'root'")[0]["id"]
    second = await create_user(mail.client, mail.token, "second-admin")
    grant_sql(mail.env.db_url, second.principal_id, "global_admin", root)
    token = await login(mail.client, second.username, second.password)
    mail.sql(
        mail.env.db_url, "UPDATE users SET password_hash = NULL WHERE username = %s", "second-admin"
    )
    refused = await mail.put(save_body(), '"mail-r0"', token=token)
    assert refused.status_code == 403
    assert problem_slug(refused) == "step-up-unavailable"
    assert mail.secrets() == []


async def test_the_sealed_key_id_is_the_mail_key(mail: Mail) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    secret = (await mail.pull()).json()["secret"]
    assert secret["kid"] == kid_of(mail.private.public_key())
    assert set(secret) == {"v", "kid", "ct"}


# --- the complete save rules --------------------------------------------------------------------


def secret_changes(event: dict[str, Any]) -> dict[str, str]:
    changes: dict[str, str] = event["after"]["mail_secret_changes"]
    return changes


async def test_a_first_save_records_set_and_a_rotation_records_replaced(mail: Mail) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    assert secret_changes(mail.events()[0]) == {"smtp_password": "set"}
    moved = {**SMTP_VALUES, "smtp": {**SMTP_VALUES["smtp"], "host": "smtp2.example.com"}}
    saved = await mail.put(save_body(moved, password="a new password 789"), '"mail-r1"')
    assert saved.status_code == 200
    assert secret_changes(mail.events()[1]) == {"smtp_password": "replaced"}
    assert mail.events()[1]["after"]["mail_secrets"]["smtp_password"] == {
        "set": True,
        "generation": 2,
    }


async def test_a_host_change_without_the_secret_is_refused_at_the_missing_slot(
    mail: Mail,
) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    moved = {**SMTP_VALUES, "smtp": {**SMTP_VALUES["smtp"], "host": "elsewhere.example.com"}}
    refused = await mail.put(save_body(moved, password=None), '"mail-r1"')
    assert refused.status_code == 422
    assert problem_slug(refused) == "mail-secret-required"
    assert refused.json()["errors"][0]["pointer"] == "/secrets/smtp_password"
    # username, port and TLS mode are bound too
    for change in ({"username": "other"}, {"port": 465}, {"tls": "implicit"}):
        again = {**SMTP_VALUES, "smtp": {**SMTP_VALUES["smtp"], **change}}
        assert (await mail.put(save_body(again, password=None), '"mail-r1"')).status_code == 422
    assert mail.secrets() == [{"name": "smtp_password", "generation": 1}]
    assert len(mail.events()) == 1


async def test_a_graph_destination_is_bound_too(mail: Mail) -> None:
    graph = {"values": GRAPH_VALUES, "secrets": {"graph_client_secret": GRAPH_SECRET}}
    first = await mail.put({**graph, "current_password": ADMIN_PASSWORD}, '"mail-r0"')
    assert first.status_code == 200, first.text
    for field in ("tenant_id", "client_id", "mailbox"):
        value = "someone@example.org" if field == "mailbox" else GRAPH_VALUES["graph"]["tenant_id"]
        if field != "mailbox":
            value = value.replace("1111", "3333")
        moved = {"provider": "graph", "graph": {**GRAPH_VALUES["graph"], field: value}}
        refused = await mail.put({"values": moved, "secrets": {}}, '"mail-r1"')
        assert refused.status_code == 422, field
        assert refused.json()["errors"][0]["pointer"] == "/secrets/graph_client_secret"
    assert len(mail.events()) == 1


async def test_switching_to_graph_clears_the_smtp_secret_and_keeps_its_fields(
    mail: Mail,
) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    graph = {
        "values": {**GRAPH_VALUES, "smtp": SMTP_VALUES["smtp"]},
        "secrets": {"graph_client_secret": GRAPH_SECRET},
        "current_password": ADMIN_PASSWORD,
    }
    switched = await mail.put(graph, '"mail-r1"')
    assert switched.status_code == 200, switched.text
    assert secret_changes(mail.events()[-1]) == {
        "graph_client_secret": "set",
        "smtp_password": "cleared",
    }
    stored = mail.sql(mail.env.db_url, "SELECT value FROM platform_setting")[0]["value"]
    assert stored["provider"] == "graph"
    assert stored["smtp"]["host"] == "smtp.example.com"
    assert mail.secrets() == [{"name": "graph_client_secret", "generation": 1}]


async def test_an_expiry_only_change_needs_no_password_and_records_no_secret_change(
    mail: Mail,
) -> None:
    graph = {"values": GRAPH_VALUES, "secrets": {"graph_client_secret": GRAPH_SECRET}}
    assert (
        await mail.put({**graph, "current_password": ADMIN_PASSWORD}, '"mail-r0"')
    ).status_code == 200
    dated = {
        "provider": "graph",
        "graph": {**GRAPH_VALUES["graph"], "secret_expires_at": "2027-06-30"},
    }
    saved = await mail.put({"values": dated, "secrets": {}}, '"mail-r1"')
    assert saved.status_code == 200, saved.text
    assert saved.json()["mail"]["secret_expiry"]["expires_on"] == "2027-06-30"
    assert secret_changes(mail.events()[-1]) == {}
    assert mail.secrets() == [{"name": "graph_client_secret", "generation": 1}]


async def test_an_entra_global_admin_is_asked_for_a_microsoft_confirmation_not_a_password(
    mail: Mail, fake_issuer: Any
) -> None:
    oid = "5b8e0f4a-1c2d-4e3f-9a7b-6c5d4e3f2a1b"
    mail.env.directory.add_principal("user", oid, tenant_id=ENTRA_TENANT_ID)
    mail.sql(
        mail.env.db_url,
        "INSERT INTO entra_registrations (kind, tenant_id, object_id, owner_folder_id,"
        " display_name, is_active, directly_registered, created_by, updated_by)"
        " VALUES ('user', %s, %s, NULL, 'Entra admin', true, true, 'test', 'test')",
        ENTRA_TENANT_ID,
        oid,
    )
    root = mail.sql(mail.env.db_url, "SELECT id FROM folder WHERE kind = 'root'")[0]["id"]
    mail.sql(
        mail.env.db_url,
        "INSERT INTO role_assignments (folder_id, principal_type, principal_id, role,"
        " created_by, updated_by) VALUES (%s, 'user', %s, 'global_admin', 'test', 'test')",
        root,
        f"entra:{ENTRA_TENANT_ID}:{oid}",
    )
    token = fake_issuer.mint_entra(oid)
    refused = await mail.put(save_body(current=None), '"mail-r0"', token=token)
    assert refused.status_code == 403, refused.text
    assert problem_slug(refused) == "step-up-required"
    # Sending a password does not help: an Entra account has no password here.
    with_password = await mail.put(save_body(), '"mail-r0"', token=token)
    assert with_password.status_code == 403
    assert problem_slug(with_password) == "step-up-required"
    assert mail.secrets() == []
    assert mail.events() == []


async def test_helm_management_refuses_a_save_with_409_and_changes_nothing(mail: Mail) -> None:
    mail.about.serve([kid_of(mail.private.public_key())], mode="helm")
    refused = await mail.put(save_body(), '"mail-r0"')
    assert refused.status_code == 409
    assert problem_slug(refused) == "settings-managed-by-helm"
    assert mail.secrets() == []
    assert mail.events() == []
    assert mail.sql(mail.env.db_url, "SELECT 1 FROM platform_setting") == []
    # A reset still works: it only returns mail to the Helm default.
    assert (await mail.delete('"mail-r0"')).status_code == 200


async def test_mailpit_evaluation_still_accepts_a_save(mail: Mail) -> None:
    mail.about.serve([kid_of(mail.private.public_key())], mode="mailpit")
    saved = await mail.put(save_body(), '"mail-r0"')
    assert saved.status_code == 200, saved.text
    assert saved.json()["mail"]["mailpit_evaluation"] is True


async def test_a_mail_service_that_cannot_be_asked_makes_a_save_503_and_a_reset_work(
    mail: Mail,
) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    mail.about.down()
    refused = await mail.put(save_body(password="another password 123"), '"mail-r1"')
    assert refused.status_code == 503
    assert problem_slug(refused) == "service-unavailable"
    assert refused.json()["detail"] == "The mail service could not be reached. Nothing was changed."
    assert mail.secrets() == [{"name": "smtp_password", "generation": 1}]
    assert len(mail.events()) == 1
    # A no-change save is refused too: Helm management cannot be confirmed.
    assert (await mail.put(save_body(password=None), '"mail-r1"')).status_code == 503
    cleared = await mail.delete('"mail-r1"')
    assert cleared.status_code == 200
    assert mail.secrets() == []


async def test_a_sealing_key_the_mail_service_cannot_open_is_503_and_changes_nothing(
    mail: Mail,
) -> None:
    mail.about.serve(["some-other-key-id"])
    refused = await mail.put(save_body(), '"mail-r0"')
    assert refused.status_code == 503
    assert problem_slug(refused) == "secret-store-unavailable"
    assert SMTP_PASSWORD not in refused.text
    assert mail.sql(mail.env.db_url, "SELECT 1 FROM login_throttle") == []  # before the password
    assert mail.secrets() == []
    assert mail.events() == []


async def test_a_secret_of_257_bytes_is_422_and_never_echoed(mail: Mail) -> None:
    secret = "é" * 128 + "a"
    assert len(secret.encode()) == 257
    refused = await mail.put(save_body(password=secret), '"mail-r0"')
    assert refused.status_code == 422
    assert secret not in refused.text
    assert (await mail.put(save_body(password="x" * 2000), '"mail-r0"')).status_code == 422
    assert mail.events() == []


async def test_two_saves_with_the_same_if_match_serialise_and_the_second_is_412(
    mail: Mail,
) -> None:
    first, second = await asyncio.gather(
        mail.put(save_body(password="first password 111"), '"mail-r0"'),
        mail.put(save_body(password="second password 222"), '"mail-r0"'),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 412]
    assert mail.secrets() == [{"name": "smtp_password", "generation": 1}]
    assert len(mail.events()) == 1


async def test_two_effective_saves_in_a_row_are_two_events_with_distinct_ids_in_order(
    mail: Mail,
) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    assert (
        await mail.put(save_body(password="rotated password 456"), '"mail-r1"')
    ).status_code == 200
    rows = mail.sql(
        mail.env.db_url,
        "SELECT event_id, after FROM outbox WHERE action = 'settings.updated' ORDER BY id",
    )
    assert len(rows) == 2
    assert rows[0]["event_id"] != rows[1]["event_id"]
    generations = [row["after"]["mail_secrets"]["smtp_password"]["generation"] for row in rows]
    assert generations == [1, 2]
    assert [secret_changes(row) for row in rows] == [
        {"smtp_password": "set"},
        {"smtp_password": "replaced"},
    ]


async def test_a_save_answers_the_mail_section_with_its_etag(mail: Mail) -> None:
    saved = await mail.put(save_body(), '"mail-r0"')
    body = saved.json()
    assert body["section"] == "mail"
    assert body["etag"] == '"mail-r1"' == saved.headers["etag"]
    assert body["values"]["smtp"]["host"] == "smtp.example.com"
    assert body["mail"]["active_method"] == "smtp"
    assert body["mail"]["source"] == "admin"
    reset = await mail.delete('"mail-r1"')
    assert reset.json()["section"] == "mail"
    assert reset.json()["values"] == {}
    assert reset.headers["etag"] == '"mail-r2"'


async def test_a_reset_lists_each_cleared_secret_and_an_empty_reset_records_nothing(
    mail: Mail,
) -> None:
    assert (await mail.delete('"mail-r0"')).status_code == 200
    assert mail.events() == []
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    assert (await mail.delete('"mail-r1"')).status_code == 200
    assert secret_changes(mail.events()[-1]) == {"smtp_password": "cleared"}
    assert len(mail.events()) == 2
    # Saving "no provider" over a reset section changes nothing: no write, no event.
    cleared = await mail.put({"values": {"provider": None}, "secrets": {}}, '"mail-r2"')
    assert cleared.status_code == 200
    assert cleared.json()["revision"] == 2
    assert len(mail.events()) == 2


async def test_a_reader_an_org_admin_and_an_admin_pat_cannot_save_or_reset(
    mail: Mail,
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
    grant_sql: Callable[..., None],
    folder_chain: Callable[..., Awaitable[tuple[str, str, str]]],
    create_pat: Callable[..., Awaitable[dict[str, Any]]],
) -> None:
    root = mail.sql(mail.env.db_url, "SELECT id FROM folder WHERE kind = 'root'")[0]["id"]
    org, _project, _team = await folder_chain(mail.client, mail.token, root, "acme")
    reader = await create_user(mail.client, mail.token, "mail-reader")
    grant_sql(mail.env.db_url, reader.principal_id, "global_reader", root)
    org_admin = await create_user(mail.client, mail.token, "mail-org-admin")
    grant_sql(mail.env.db_url, org_admin.principal_id, "org_admin", org)
    tokens = {
        "reader": await login(mail.client, reader.username, reader.password),
        "org admin": await login(mail.client, org_admin.username, org_admin.password),
    }
    for who, token in tokens.items():
        put = await mail.put(save_body(), '"mail-r0"', token=token)
        assert put.status_code == 403, who
        assert problem_slug(put) != "step-up-required", who
        deleted = await mail.client.delete(MAIL, headers=bearer(token, **{"If-Match": '"mail-r0"'}))
        assert deleted.status_code == 403, who
    pat = (await create_pat(mail.client, mail.token))["token"]
    put = await mail.put(save_body(), '"mail-r0"', token=pat)
    assert put.status_code == 403
    assert problem_slug(put) == "interactive-session-required"
    deleted = await mail.client.delete(MAIL, headers=bearer(pat, **{"If-Match": '"mail-r0"'}))
    assert deleted.status_code == 403
    assert problem_slug(deleted) == "interactive-session-required"
    assert mail.secrets() == []
