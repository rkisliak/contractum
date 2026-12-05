"""resolve_destination: fresh DNS on every send, refuse-any, one closed refusal code."""

from __future__ import annotations

import logging
import socket
from collections.abc import Sequence
from typing import Any

import pytest
from dc_mail.guards import resolve_destination
from dc_mail.transport import DeliveryFailed

pytestmark = pytest.mark.unit

PORTS = (25, 465, 587, 2525)


def _answer(*addresses: str) -> list[tuple[Any, Any, Any, str, tuple[Any, ...]]]:
    return [
        (
            socket.AF_INET6 if ":" in a else socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            (a, 587, 0, 0) if ":" in a else (a, 587),
        )
        for a in addresses
    ]


class StubResolver:
    def __init__(self, *rounds: Sequence[Any] | BaseException) -> None:
        self.rounds = list(rounds)
        self.calls: list[tuple[str, int]] = []

    async def __call__(self, host: str, port: int) -> Sequence[Any]:
        self.calls.append((host, port))
        outcome = self.rounds.pop(0) if len(self.rounds) > 1 else self.rounds[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


async def _resolve(
    host: str,
    resolver: StubResolver,
    *,
    port: int = 587,
    hosts: Sequence[str] | None = None,
    timeout_s: float | None = None,
) -> list[str]:
    return await resolve_destination(
        host,
        port,
        allowed_hosts=hosts,
        allowed_ports=PORTS,
        resolver=resolver,
        timeout_s=timeout_s,
    )


async def test_every_allowed_answer_is_returned_in_resolver_order_without_duplicates() -> None:
    resolver = StubResolver(_answer("10.0.0.9", "192.168.1.2", "10.0.0.9", "fd00::7"))
    assert await _resolve("relay.example.com", resolver) == ["10.0.0.9", "192.168.1.2", "fd00::7"]


async def test_one_denied_answer_refuses_the_whole_host() -> None:
    resolver = StubResolver(_answer("10.0.0.9", "169.254.169.254"))
    with pytest.raises(DeliveryFailed) as caught:
        await _resolve("relay.example.com", resolver)
    assert caught.value.code == "connection-failed"


async def test_a_name_that_does_not_resolve_is_a_connection_failure() -> None:
    resolver = StubResolver(socket.gaierror(-2, "no such host"))
    with pytest.raises(DeliveryFailed) as caught:
        await _resolve("relay.example.com", resolver)
    assert caught.value.code == "connection-failed"


async def test_an_empty_answer_is_a_connection_failure() -> None:
    resolver = StubResolver([])
    with pytest.raises(DeliveryFailed) as caught:
        await _resolve("relay.example.com", resolver)
    assert caught.value.code == "connection-failed"


async def test_an_allowed_ip_literal_is_returned_without_a_lookup() -> None:
    resolver = StubResolver(_answer("127.0.0.1"))
    assert await _resolve("10.1.2.3", resolver) == ["10.1.2.3"]
    assert resolver.calls == []


@pytest.mark.parametrize("literal", ["127.0.0.1", "::1", "169.254.169.254", "::ffff:127.0.0.1"])
async def test_a_denied_ip_literal_is_refused_without_a_lookup(literal: str) -> None:
    resolver = StubResolver(_answer("10.0.0.9"))
    with pytest.raises(DeliveryFailed) as caught:
        await _resolve(literal, resolver)
    assert caught.value.code == "connection-failed"
    assert resolver.calls == []


async def test_a_port_off_the_list_is_refused_before_any_lookup() -> None:
    resolver = StubResolver(_answer("10.0.0.9"))
    for port in (2524, 1025, 22):
        with pytest.raises(DeliveryFailed) as caught:
            await _resolve("relay.example.com", resolver, port=port)
        assert caught.value.code == "connection-failed"
    assert await _resolve("relay.example.com", resolver, port=2525) == ["10.0.0.9"]
    assert resolver.calls == [("relay.example.com", 2525)]


async def test_a_host_off_a_set_allow_list_is_refused_before_any_lookup() -> None:
    resolver = StubResolver(_answer("10.0.0.9"))
    allow = ["relay.example.com", "*.corp.example"]
    for host in ("corp.example", "other.example.com", "10.0.0.9"):
        with pytest.raises(DeliveryFailed):
            await _resolve(host, resolver, hosts=allow)
    assert resolver.calls == []
    assert await _resolve("b.a.corp.example", resolver, hosts=allow) == ["10.0.0.9"]


async def test_the_resolver_is_asked_on_every_call_so_a_changed_answer_is_caught() -> None:
    resolver = StubResolver(_answer("10.0.0.9"), _answer("169.254.169.254"))
    assert await _resolve("relay.example.com", resolver) == ["10.0.0.9"]
    with pytest.raises(DeliveryFailed) as caught:
        await _resolve("relay.example.com", resolver)
    assert caught.value.code == "connection-failed"
    assert len(resolver.calls) == 2


async def test_a_lookup_that_does_not_answer_in_time_is_a_connection_failure() -> None:
    import asyncio

    async def slow(host: str, port: int) -> Sequence[Any]:
        await asyncio.sleep(5)
        return _answer("10.0.0.9")

    with pytest.raises(DeliveryFailed) as caught:
        await resolve_destination(
            "relay.example.com",
            587,
            allowed_hosts=None,
            allowed_ports=PORTS,
            resolver=slow,
            timeout_s=0.05,
        )
    assert caught.value.code == "connection-failed"


async def test_the_system_resolver_is_used_by_default_and_loopback_is_refused() -> None:
    with pytest.raises(DeliveryFailed) as caught:
        await resolve_destination("localhost", 587, allowed_hosts=None, allowed_ports=PORTS)
    assert caught.value.code == "connection-failed"


async def test_a_refusal_names_neither_the_host_nor_an_address(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    secret_host = "relay-secret-name.example.com"
    for resolver in (
        StubResolver(_answer("169.254.169.254")),
        StubResolver(socket.gaierror(-2, secret_host)),
    ):
        with pytest.raises(DeliveryFailed) as caught:
            await _resolve(secret_host, resolver)
        text = repr(caught.value) + str(caught.value) + repr(caught.value.__cause__)
        assert secret_host not in text
        assert "169.254" not in text
        assert caught.value.__context__ is None or caught.value.__suppress_context__
    assert secret_host not in caplog.text
    assert "169.254" not in caplog.text
