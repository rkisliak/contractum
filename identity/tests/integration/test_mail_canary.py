"""No identity channel can carry a planted mail secret (the identity half of the canary test).

An SMTP password and a Graph client secret made of recognisable canary text are saved through the
real routes. Every body and header identity answers, every outbox payload, every log line and every
column of every table is then searched for each canary in its raw, hex and base64 forms. The
envelope that holds a canary is ciphertext, so only the sealed bytes may exist anywhere.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import structlog.testing

pytestmark = pytest.mark.integration

ADMIN_PASSWORD = "an admin password of 30 chars!"  # noqa: S105 - the fixture admin's test password
WRONG_PASSWORD = f"canary-wrong-password-{uuid.uuid4()}"  # noqa: S105 - a test value
MAIL = "/api/v1/identity/settings/mail"
SETTINGS = "/api/v1/identity/settings"
INTERNAL_MAIL = "/internal/v1/settings/mail"
SMTP = {"host": "smtp.example.com", "port": 587, "tls": "starttls", "username": "mailer"}
GRAPH = {
    "tenant_id": "11111111-1111-4111-8111-111111111111",
    "client_id": "22222222-2222-4222-8222-222222222222",
    "mailbox": "noreply@example.com",
}


def forms(canary: str) -> list[str]:
    """The canary as text, hex and base64 (standard and URL-safe, at all three byte alignments)."""
    raw = canary.encode()
    found = [canary, raw.hex()]
    for shift in range(3):
        for encode in (base64.b64encode, base64.urlsafe_b64encode):
            encoded = encode(b"\0" * shift + raw).decode()
            found.append(encoded[4:-4])  # only whole groups that hold canary bytes alone
    return found


class Channels:
    """Everything identity emitted during the test, as text."""

    def __init__(self) -> None:
        self.parts: list[tuple[str, str]] = []

    def take(self, label: str, response: Any) -> Any:
        self.parts.append((f"{label} body", response.text))
        self.parts.append((f"{label} headers", json.dumps(dict(response.headers))))
        return response

    def add(self, label: str, text: str) -> None:
        self.parts.append((label, text))

    def assert_clean(self, canaries: list[str]) -> None:
        for canary in canaries:
            for needle in forms(canary):
                for label, text in self.parts:
                    assert needle not in text, f"{label} carries a canary ({needle[:12]}...)"


@pytest.fixture
async def world(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: Callable[[Any, Any], Awaitable[str]],
    tmp_path: Path,
    mail_keypair: Callable[[Path], Any],
    mail_about: Any,
) -> AsyncIterator[tuple[Any, Any, str, Path]]:
    keys = mail_keypair(tmp_path)
    mail_about.serve([keys.kid])
    env = make_identity(mail_secret_public_key_file=keys.public_path)
    async with asgi_client(env.app) as client:
        yield env, client, await admin_token(client, env), keys.public_path


async def test_a_planted_smtp_password_and_graph_secret_reach_no_identity_channel(
    world: tuple[Any, Any, str, Path],
    sql: Callable[..., list[dict[str, Any]]],
) -> None:
    env, client, token, key_file = world
    smtp_canary = f"canary-smtp-{uuid.uuid4()}"
    graph_canary = f"canary-graph-{uuid.uuid4()}"
    channels = Channels()

    def headers(etag: str | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", **({"If-Match": etag} if etag else {})}

    async def etag() -> str:
        listed = await client.get(SETTINGS, headers=headers())
        return str(next(s["etag"] for s in listed.json()["sections"] if s["section"] == "mail"))

    with structlog.testing.capture_logs() as logs:
        saved_smtp = channels.take(
            "PUT smtp",
            await client.put(
                MAIL,
                json={
                    "values": {"provider": "smtp", "smtp": SMTP},
                    "secrets": {"smtp_password": smtp_canary},
                    "current_password": ADMIN_PASSWORD,
                },
                headers=headers(await etag()),
            ),
        )
        assert saved_smtp.status_code == 200, saved_smtp.text
        channels.take(
            "GET internal smtp", await client.get(INTERNAL_MAIL, headers=headers())
        )  # ciphertext only

        wrong = channels.take(
            "PUT wrong password",
            await client.put(
                MAIL,
                json={
                    "values": {"provider": "graph", "graph": GRAPH},
                    "secrets": {"graph_client_secret": graph_canary},
                    "current_password": WRONG_PASSWORD,
                },
                headers=headers(await etag()),
            ),
        )
        assert wrong.status_code == 403
        assert wrong.json()["type"].endswith("step-up-invalid")

        oversize = (smtp_canary + "a" * 300)[:257]
        refused = channels.take(
            "PUT 257 bytes",
            await client.put(
                MAIL,
                json={
                    "values": {"provider": "smtp", "smtp": SMTP},
                    "secrets": {"smtp_password": oversize},
                    "current_password": ADMIN_PASSWORD,
                },
                headers=headers(await etag()),
            ),
        )
        assert refused.status_code == 422
        channels.add("oversize secret", oversize)

        saved_graph = channels.take(
            "PUT graph",
            await client.put(
                MAIL,
                json={
                    "values": {"provider": "graph", "graph": GRAPH},
                    "secrets": {"graph_client_secret": graph_canary},
                    "current_password": ADMIN_PASSWORD,
                },
                headers=headers(await etag()),
            ),
        )
        assert saved_graph.status_code == 200, saved_graph.text
        # A broken key file makes identity log a warning while a canary is in the request.
        good_key = key_file.read_bytes()
        key_file.write_bytes(b"not a key")
        unavailable = channels.take(
            "PUT with a broken key file",
            await client.put(
                MAIL,
                json={
                    "values": {"provider": "graph", "graph": {**GRAPH, "mailbox": "b@example.com"}},
                    "secrets": {"graph_client_secret": graph_canary},
                    "current_password": ADMIN_PASSWORD,
                },
                headers=headers(await etag()),
            ),
        )
        key_file.write_bytes(good_key)
        assert unavailable.status_code == 503
        channels.take("GET internal graph", await client.get(INTERNAL_MAIL, headers=headers()))
        channels.take("GET settings", await client.get(SETTINGS, headers=headers()))
        channels.take("GET export", await client.get(f"{SETTINGS}/export", headers=headers()))
        channels.take("GET about", await client.get(f"{SETTINGS}/about", headers=headers()))
        channels.take("DELETE", await client.delete(MAIL, headers=headers(await etag())))

    assert "mail_secret_public_key_unusable" in {entry["event"] for entry in logs}
    for entry in logs:
        channels.add("log event", json.dumps(entry, default=str))
    # The oversize text is a canary prefix padded with letters: only its canary prefix is checked.
    channels.parts = [part for part in channels.parts if part[0] != "oversize secret"]
    outbox = sql(env.db_url, "SELECT action, before, after, detail FROM outbox")
    assert [row["action"] for row in outbox].count("settings.updated") == 3  # two saves, one reset
    channels.add("outbox", json.dumps(outbox, default=str))
    tables = [
        row["table_name"]
        for row in sql(
            env.db_url,
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'",
        )
    ]
    assert {"platform_setting", "platform_secret", "outbox"} <= set(tables)
    for table in tables:
        rows = sql(env.db_url, f'SELECT t::text AS row FROM "{table}" t')  # noqa: S608
        channels.add(f"table {table}", "\n".join(row["row"] for row in rows))

    channels.assert_clean([smtp_canary, graph_canary, WRONG_PASSWORD])
    assert len(channels.parts) > 20  # the search ran over real material


async def test_the_search_finds_a_canary_that_is_there() -> None:
    """A guard against a vacuous canary test: each encoded form is found when it is present."""
    canary = f"canary-{uuid.uuid4()}"
    for needle in forms(canary):
        channels = Channels()
        channels.add("leaky", f"prefix {needle} suffix")
        with pytest.raises(AssertionError):
            channels.assert_clean([canary])
