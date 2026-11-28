"""The shared IPv6 unfolding that the mail and the webhook guards both use."""

from __future__ import annotations

import ipaddress

import pytest
from dc_core.netguard import embedded_ipv4, parse_address

pytestmark = pytest.mark.unit


def _v6(text: str) -> ipaddress.IPv6Address:
    return ipaddress.IPv6Address(text)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("::ffff:10.0.0.1", ["10.0.0.1"]),
        ("::127.0.0.1", ["127.0.0.1"]),
        ("2002:a9fe:a9fe::1", ["169.254.169.254"]),
        ("64:ff9b::7f00:1", ["127.0.0.1"]),
        ("64:ff9b:1:7f00:0:100::", ["127.0.0.1"]),
        ("2001:0:4136:e378:8000:63bf:7fff:fffe", ["65.54.227.120", "128.0.0.1"]),
    ],
)
def test_a_translation_form_yields_the_ipv4_addresses_inside_it(
    address: str, expected: list[str]
) -> None:
    assert embedded_ipv4(_v6(address)) == [ipaddress.IPv4Address(x) for x in expected]


@pytest.mark.parametrize("address", ["::", "::1", "2606:2800:220:1::1", "fe80::1", "fc00::1"])
def test_a_plain_ipv6_address_carries_no_ipv4_address(address: str) -> None:
    assert embedded_ipv4(_v6(address)) == []


def test_parse_address_drops_a_zone_and_reports_garbage_as_none() -> None:
    assert parse_address("fe80::1%eth0") == _v6("fe80::1")
    assert parse_address("10.0.0.1") == ipaddress.IPv4Address("10.0.0.1")
    assert parse_address("not-an-address") is None
    assert parse_address("") is None
