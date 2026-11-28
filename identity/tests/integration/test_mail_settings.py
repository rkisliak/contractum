"""Admin-managed outgoing mail in identity: save, seal, store, internal pull, open, reset.

Phase 17. The tracer is the first test: an admin saves an SMTP setup with a password, identity
stores only ciphertext, the internal route hands the setup and envelope back and the mail private
key opens it to the same password. The mail private key never exists in identity's configuration:
the tests keep it only to play the mail service's side.
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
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


def keypair(directory: Path) -> tuple[Path, rsa.RSAPrivateKey]:
    """A mail key pair: the public PEM goes to identity, the private key plays the mail service."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    public_path = directory / "mail_secret_public_key.pem"
    public_path.write_bytes(
        private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return public_path, private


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
) -> None:
    public_path, private = keypair(tmp_path)
    env = make_identity(mail_secret_public_key_file=public_path)
    async with asgi_client(env.app) as client:
        token = await admin_token(client, env)

        saved = await client.put(
            MAIL, json=save_body(), headers=bearer(token, **{"If-Match": '"mail-r0"'})
        )
        assert saved.status_code == 200, saved.text
        assert saved.headers["etag"] == '"mail-r1"'
        assert saved.json()["secrets"] == {"smtp_password": True, "graph_client_secret": False}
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
        assert cleared.json()["secrets"] == {"smtp_password": False, "graph_client_secret": False}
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
) -> AsyncIterator[Mail]:
    public_path, private = keypair(tmp_path)
    env = make_identity(mail_secret_public_key_file=public_path)
    async with asgi_client(env.app) as client:
        yield Mail(env, client, await admin_token(client, env), private, sql, tmp_path)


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
    assert again.json()["secrets"]["smtp_password"] is True
    assert len(mail.events()) == 1
    # Clearing the provider is a destination change: it needs the password, and it drops the secret.
    clearing = {"values": {"provider": None}, "secrets": {}}
    unconfirmed = await mail.put(clearing, '"mail-r1"')
    assert unconfirmed.status_code == 403
    assert problem_slug(unconfirmed) == "step-up-required"
    cleared = await mail.put({**clearing, "current_password": ADMIN_PASSWORD}, '"mail-r1"')
    assert cleared.status_code == 200
    assert cleared.json()["revision"] == 2
    assert cleared.json()["secrets"]["smtp_password"] is False
    assert mail.secrets() == []
    assert (await mail.pull()).json()["provider"] is None


async def test_switching_provider_seals_the_new_secret_and_drops_the_old_one(mail: Mail) -> None:
    assert (await mail.put(save_body(), '"mail-r0"')).status_code == 200
    graph = {"values": GRAPH_VALUES, "secrets": {"graph_client_secret": GRAPH_SECRET}}
    switched = await mail.put({**graph, "current_password": ADMIN_PASSWORD}, '"mail-r1"')
    assert switched.status_code == 200, switched.text
    assert switched.json()["secrets"] == {"smtp_password": False, "graph_client_secret": True}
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
) -> None:
    public_path, private = keypair(tmp_path)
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
) -> None:
    public_path = tmp_path / "later" / "mail_secret_public_key.pem"
    env = make_identity(mail_secret_public_key_file=public_path)
    async with asgi_client(env.app) as client:
        token = await admin_token(client, env)
        headers = bearer(token, **{"If-Match": '"mail-r0"'})
        assert (await client.put(MAIL, json=save_body(), headers=headers)).status_code == 503
        public_path.parent.mkdir()
        keypair_path, _private = keypair(public_path.parent)
        assert keypair_path == public_path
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
