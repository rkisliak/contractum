"""The save-time check of an SMTP destination (phase 17): the rules the mail service applies at
every send, applied once more when an admin saves, with one fixed answer per field.

The name lookup is the ``mail_dns`` fixture of the conftest (no test touches the network).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.integration

ADMIN_PASSWORD = "an admin password of 30 chars!"  # noqa: S105 - the fixture admin's test password
SMTP_PASSWORD = "correct horse battery staple"  # noqa: S105 - a test value
HOST_REFUSED = "This host could not be used."
PORT_REFUSED = "This port is not allowed."


def smtp(
    host: str = "smtp.example.com", port: int = 587, username: str = "mailer"
) -> dict[str, Any]:
    return {
        "provider": "smtp",
        "smtp": {"host": host, "port": port, "tls": "starttls", "username": username},
    }


def body(values: dict[str, Any]) -> dict[str, Any]:
    return {
        "values": values,
        "secrets": {"smtp_password": SMTP_PASSWORD},
        "current_password": ADMIN_PASSWORD,
    }


@dataclass
class Saver:
    env: Any
    client: Any
    token: str
    about: Any
    key_id: str
    sql: Callable[..., list[dict[str, Any]]]

    async def save(self, values: dict[str, Any], etag: str = '"mail-r0"') -> Any:
        return await self.client.put(
            "/api/v1/identity/settings/mail",
            json=body(values),
            headers={"Authorization": f"Bearer {self.token}", "If-Match": etag},
        )

    def serve(self, **facts: Any) -> None:
        self.about.serve([self.key_id], **facts)

    def stored(self) -> list[dict[str, Any]]:
        return self.sql(self.env.db_url, "SELECT 1 FROM platform_setting WHERE section = 'mail'")


@pytest.fixture
async def saver(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: Callable[[Any, Any], Awaitable[str]],
    sql: Callable[..., list[dict[str, Any]]],
    tmp_path: Path,
    mail_keypair: Callable[[Path], Any],
    mail_about: Any,
) -> AsyncIterator[Saver]:
    keys = mail_keypair(tmp_path)
    mail_about.serve([keys.kid])
    env = make_identity(mail_secret_public_key_file=keys.public_path)
    async with asgi_client(env.app) as client:
        yield Saver(env, client, await admin_token(client, env), mail_about, keys.kid, sql)


def refusal(response: Any, pointer: str, detail: str) -> None:
    assert response.status_code == 422, response.text
    assert response.json()["errors"] == [{"pointer": pointer, "detail": detail}]
    assert str(response.json()["type"]).endswith("validation-error")


async def test_a_port_outside_the_allow_list_is_refused_with_the_fixed_message(
    saver: Saver,
) -> None:
    saver.serve(allowed_ports=[587])
    refused = await saver.save(smtp(port=2525))
    refusal(refused, "/body/values/smtp/port", PORT_REFUSED)
    assert saver.stored() == []
    assert (await saver.save(smtp(port=587))).status_code == 200


async def test_a_host_outside_the_allow_list_is_refused_and_the_rest_pass(saver: Saver) -> None:
    saver.serve(allowed_hosts=["relay.example.com", "*.mail.example.org"])
    refusal(
        await saver.save(smtp(host="other.example.com")), "/body/values/smtp/host", HOST_REFUSED
    )
    # the bare parent of a wildcard entry and an IP literal never match
    refusal(await saver.save(smtp(host="mail.example.org")), "/body/values/smtp/host", HOST_REFUSED)
    refusal(await saver.save(smtp(host="10.0.0.5")), "/body/values/smtp/host", HOST_REFUSED)
    assert saver.stored() == []
    assert (await saver.save(smtp(host="Relay.Example.com"))).status_code == 200
    assert (await saver.save(smtp(host="a.mail.example.org"), '"mail-r1"')).status_code == 200


@pytest.mark.parametrize(
    "answer",
    [
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["10.0.0.1", "127.0.0.1"],
        ["::1"],
        ["::ffff:127.0.0.1"],
        ["64:ff9b::7f00:1"],
        ["0.1.2.3"],  # 0.0.0.0/8 is refused
        [],
        OSError("name not known"),
    ],
    ids=[
        "loopback",
        "metadata",
        "mixed",
        "ipv6-loopback",
        "ipv4-mapped",
        "nat64",
        "zero-network",
        "empty",
        "unresolvable",
    ],
)
async def test_a_host_that_does_not_resolve_to_allowed_addresses_is_refused(
    saver: Saver, mail_dns: dict[str, Any], answer: Any
) -> None:
    mail_dns["smtp.example.com"] = answer
    refused = await saver.save(smtp())
    refusal(refused, "/body/values/smtp/host", HOST_REFUSED)
    text = refused.text
    assert "smtp.example.com" not in text
    for address in answer if isinstance(answer, list) else []:
        assert address not in text
    assert saver.stored() == []
    # the password was never checked or counted: the destination is refused first
    assert saver.sql(saver.env.db_url, "SELECT 1 FROM login_throttle") == []


async def test_a_slow_lookup_is_refused_like_any_other(
    saver: Saver, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    async def never(host: str, port: int) -> list[Any]:
        await asyncio.sleep(60)
        return []

    monkeypatch.setattr("dc_identity.mail_destination._system_resolver", never)
    monkeypatch.setattr("dc_identity.mail_destination.LOOKUP_TIMEOUT_S", 0.05)
    refusal(await saver.save(smtp()), "/body/values/smtp/host", HOST_REFUSED)


async def test_private_relays_and_ip_literals_are_accepted_and_a_literal_is_not_looked_up(
    saver: Saver, mail_dns: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    mail_dns["relay.corp.example"] = ["10.0.0.5", "fd00::5"]
    assert (await saver.save(smtp(host="relay.corp.example"))).status_code == 200

    looked_up: list[str] = []

    async def spy(host: str, port: int) -> list[Any]:
        looked_up.append(host)
        return [(2, 1, 6, "", ("203.0.113.9", port))]

    monkeypatch.setattr("dc_identity.mail_destination._system_resolver", spy)
    literal = await saver.save(smtp(host="192.168.1.20"), '"mail-r1"')
    assert literal.status_code == 200, literal.text
    assert looked_up == []
    for bad in ("127.0.0.1", "169.254.169.254", "::1", "::ffff:169.254.169.254"):
        refused = await saver.save(smtp(host=bad), '"mail-r2"')
        refusal(refused, "/body/values/smtp/host", HOST_REFUSED)
    assert looked_up == []


async def test_only_a_changed_host_or_port_is_checked_again(
    saver: Saver, mail_dns: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await saver.save(smtp())).status_code == 200
    calls: list[str] = []

    async def spy(host: str, port: int) -> list[Any]:
        calls.append(host)
        raise OSError("down")

    monkeypatch.setattr("dc_identity.mail_destination._system_resolver", spy)
    # a new user name keeps the host and the port: nothing is resolved, so the save goes through
    renamed = await saver.save(smtp(username="other-mailer"), '"mail-r1"')
    assert renamed.status_code == 200, renamed.text
    assert calls == []
    # a changed host is resolved and, here, refused
    refusal(
        await saver.save(smtp(host="new.example.com", username="other-mailer"), '"mail-r2"'),
        "/body/values/smtp/host",
        HOST_REFUSED,
    )
    assert calls == ["new.example.com"]


async def test_a_graph_save_resolves_nothing(saver: Saver, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def spy(host: str, port: int) -> list[Any]:
        calls.append(host)
        return []

    monkeypatch.setattr("dc_identity.mail_destination._system_resolver", spy)
    saver.serve(allowed_ports=[], allowed_hosts=["nothing.example.com"])
    graph = {
        "provider": "graph",
        "graph": {
            "tenant_id": "11111111-1111-4111-8111-111111111111",
            "client_id": "22222222-2222-4222-8222-222222222222",
            "mailbox": "noreply@example.com",
        },
    }
    saved = await saver.client.put(
        "/api/v1/identity/settings/mail",
        json={
            "values": graph,
            "secrets": {"graph_client_secret": "graph-client-secret-canary-0123456789"},
            "current_password": ADMIN_PASSWORD,
        },
        headers={"Authorization": f"Bearer {saver.token}", "If-Match": '"mail-r0"'},
    )
    assert saved.status_code == 200, saved.text
    assert calls == []


async def test_no_refusal_names_the_rule_or_the_address(
    saver: Saver, mail_dns: dict[str, Any]
) -> None:
    mail_dns["loop.example.com"] = ["127.0.0.1"]
    saver.serve(allowed_hosts=["allowed.example.com"])
    listed = await saver.save(smtp(host="loop.example.com"))
    saver.serve()
    resolved = await saver.save(smtp(host="loop.example.com"))
    for refused in (listed, resolved):
        assert json.loads(refused.text)["errors"][0]["detail"] == HOST_REFUSED
        assert "127.0.0.1" not in refused.text
        assert "loop.example.com" not in refused.text
