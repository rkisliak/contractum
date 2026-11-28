"""Admin-managed outgoing mail in identity: save, seal, store, internal pull, open, reset.

Phase 17. The tracer is the first test: an admin saves an SMTP setup with a password, identity
stores only ciphertext, the internal route hands the setup and envelope back and the mail private
key opens it to the same password. The mail private key never exists in identity's configuration:
the tests keep it only to play the mail service's side.
"""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_core.secret_box import destination_of, open_secret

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
