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
        # 64:ff9b:1::/48 yields the /48, /56, /64 and /96 layouts (RFC 6052), in that order
        (
            "64:ff9b:1:7f00:0:100::",
            ["127.0.0.1", "0.0.1.0", "0.1.0.0", str(ipaddress.IPv4Address(0))],
        ),
        ("64:ff9b:1:808:8:808:808:808", ["8.8.8.8"]),
        ("2001:0:4136:e378:8000:63bf:7fff:fffe", ["65.54.227.120", "128.0.0.1"]),
    ],
)
def test_a_translation_form_yields_the_ipv4_addresses_inside_it(
    address: str, expected: list[str]
) -> None:
    assert embedded_ipv4(_v6(address)) == [ipaddress.IPv4Address(x) for x in expected]


@pytest.mark.parametrize(
    ("address", "hidden"),
    [
        ("64:ff9b:1:a00:0:500:7f00:1", "127.0.0.1"),  # a /96 translator prefix
        ("64:ff9b:1:a00:a9:fea9:fe00:0", "169.254.169.254"),  # a /64 translator prefix
        ("64:ff9b:1:a7f:0:1::", "127.0.0.1"),  # a /56 translator prefix
    ],
)
def test_a_local_use_nat64_address_yields_the_ipv4_address_of_every_prefix_length(
    address: str, hidden: str
) -> None:
    """The operator's prefix inside 64:ff9b:1::/48 is unknown, so no layout may be skipped."""
    assert ipaddress.IPv4Address(hidden) in embedded_ipv4(_v6(address))


@pytest.mark.parametrize("address", ["::", "::1", "2606:2800:220:1::1", "fe80::1", "fc00::1"])
def test_a_plain_ipv6_address_carries_no_ipv4_address(address: str) -> None:
    assert embedded_ipv4(_v6(address)) == []


def test_parse_address_drops_a_zone_and_reports_garbage_as_none() -> None:
    assert parse_address("fe80::1%eth0") == _v6("fe80::1")
    assert parse_address("10.0.0.1") == ipaddress.IPv4Address("10.0.0.1")
    assert parse_address("not-an-address") is None
    assert parse_address("") is None
