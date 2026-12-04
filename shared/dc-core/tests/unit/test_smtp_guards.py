"""The pure guard functions for an admin-set SMTP destination."""

from __future__ import annotations

import ipaddress

import pytest
from dc_core.mail import DEFAULT_SMTP_PORTS, denied_address, smtp_host_allowed, smtp_port_allowed

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.255.255.254",
        "::1",
        "::ffff:127.0.0.1",
        "::127.0.0.1",
        "169.254.169.254",
        "::ffff:169.254.169.254",
        "fe80::1",
        "fe80::1%eth0",
        "fec0::1",
        str(ipaddress.IPv4Address(0)),  # the unspecified address
        "0.1.2.3",
        "::",
        "::ffff:0.0.0.0",
        "224.0.0.1",
        "239.255.255.250",
        "ff02::1",
        "240.0.0.1",
        "255.255.255.255",
        "not-an-address",
        "",
    ],
)
def test_a_dangerous_or_unparsable_address_is_denied(address: str) -> None:
    assert denied_address(address) is True


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.5",
        "172.16.1.1",
        "192.168.1.1",
        "100.64.0.1",
        "fd00::1",
        "fd00:ec2::254",
        "::ffff:10.0.0.5",
        "8.8.8.8",
        "2001:4860:4860::8888",
    ],
)
def test_a_private_or_public_address_is_allowed(address: str) -> None:
    assert denied_address(address) is False


def _teredo(server: str, client: str, flags: int = 0x8000, port: int = 0x63BF) -> str:
    """A Teredo address (2001::/32) of ``server`` and ``client`` (the client is stored inverted)."""
    packed = (
        bytes([0x20, 0x01, 0, 0])
        + ipaddress.IPv4Address(server).packed
        + flags.to_bytes(2, "big")
        + (port ^ 0xFFFF).to_bytes(2, "big")
        + (int(ipaddress.IPv4Address(client)) ^ 0xFFFFFFFF).to_bytes(4, "big")
    )
    return str(ipaddress.IPv6Address(packed))


def _nat64_48(prefix: str, v4: str) -> str:
    """An address under a /48 NAT64 prefix: the IPv4 address sits in bits 48-63 and 72-87."""
    octets = ipaddress.IPv4Address(v4).packed
    base = ipaddress.IPv6Address(prefix).packed
    packed = base[:6] + octets[:2] + b"\x00" + octets[2:] + b"\x00" * 5
    return str(ipaddress.IPv6Address(packed))


@pytest.mark.parametrize(
    "address",
    [
        # IPv4-mapped, hex written
        "::ffff:7f00:1",
        "::ffff:a9fe:a9fe",
        "0:0:0:0:0:ffff:7f00:1",
        # 6to4 (2002::/16) of a denied IPv4 address
        "2002:7f00:1::",
        "2002:7f00:1::1",
        "2002:a9fe:a9fe::1",
        "2002:0:0::1",
        "2002:e000:1::1",
        "2002:ffff:ffff::1",
        # NAT64 well-known prefix (64:ff9b::/96)
        "64:ff9b::7f00:1",
        "64:ff9b::127.0.0.1",
        "64:ff9b::a9fe:a9fe",
        "64:ff9b::e000:1",
        "64:ff9b::",
        # NAT64 local-use prefix (64:ff9b:1::/48, RFC 6052 layout)
        _nat64_48("64:ff9b:1::", "127.0.0.1"),
        _nat64_48("64:ff9b:1::", "169.254.169.254"),
        _nat64_48("64:ff9b:1::", "224.0.0.1"),
        # The same block with a longer translator prefix (RFC 8215 allows /56, /64 or /96 inside
        # it): the /48 layout reads an allowed 10.0.5.0, the /96 layout the loopback.
        "64:ff9b:1:a00:0:500:7f00:1",
        "64:ff9b:1:a00:a9:fea9:fe00:0",  # /64 layout: 169.254.169.254
        "64:ff9b:1:a7f:0:1::",  # /56 layout: 127.0.0.1
        # The /48 form of an allowed address ends in zeros, which a /96 prefix reads as 0.0.0.0
        _nat64_48("64:ff9b:1::", "8.8.8.8"),
        # Teredo (2001::/32): a denied client, a denied server, or both
        _teredo("65.54.227.120", "127.0.0.1"),
        _teredo("65.54.227.120", "169.254.169.254"),
        _teredo("127.0.0.1", "8.8.8.8"),
        _teredo(str(ipaddress.IPv4Address(0)), "8.8.8.8"),
    ],
)
def test_an_ipv6_form_that_embeds_a_denied_ipv4_address_is_denied(address: str) -> None:
    assert denied_address(address) is True


@pytest.mark.parametrize(
    "address",
    [
        "::ffff:808:808",
        "2002:808:808::1",
        "2002:a00:5::1",  # 6to4 of 10.0.0.5: private is allowed like 10.0.0.5 itself
        "64:ff9b::808:808",
        "64:ff9b::a00:5",
        "64:ff9b:1:808:8:808:808:808",  # 8.8.8.8 in every local-use layout
        "64:ff9b:1:a0a:a:a0a:a0a:a0a",  # 10.10.10.10 in every local-use layout
        _teredo("65.54.227.120", "8.8.8.8"),
        _teredo("65.54.227.120", "10.0.0.5"),
    ],
)
def test_an_ipv6_form_that_embeds_an_allowed_ipv4_address_is_allowed(address: str) -> None:
    assert denied_address(address) is False


def test_the_helpers_build_the_forms_they_claim() -> None:
    teredo = ipaddress.IPv6Address(_teredo("65.54.227.120", "192.168.0.1"))
    assert teredo.teredo == (
        ipaddress.IPv4Address("65.54.227.120"),
        ipaddress.IPv4Address("192.168.0.1"),
    )
    assert ipaddress.IPv6Address(_nat64_48("64:ff9b:1::", "1.2.3.4")) in ipaddress.ip_network(
        "64:ff9b:1::/48"
    )


@pytest.mark.parametrize("patterns", [None, []])
@pytest.mark.parametrize("host", ["relay.example.com", "10.0.0.5", "::1", "anything"])
def test_without_an_allow_list_every_host_passes(host: str, patterns: list[str] | None) -> None:
    assert smtp_host_allowed(host, patterns) is True


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("relay.example.com", True),
        ("RELAY.example.com.", True),
        ("a.corp.example", True),
        ("b.a.corp.example", True),
        ("A.Corp.Example", True),
        ("corp.example", False),
        ("relay.example.com.evil", False),
        ("xrelay.example.com", False),
        ("evilcorp.example", False),
        ("10.0.0.5", False),
        ("::1", False),
    ],
)
def test_an_allow_list_matches_exact_names_and_wildcard_subdomains(
    host: str, expected: bool
) -> None:
    assert smtp_host_allowed(host, ["relay.example.com", "*.corp.example"]) is expected


def test_an_entry_in_capitals_still_matches() -> None:
    assert smtp_host_allowed("relay.example.com", ["RELAY.example.com"]) is True


def test_an_ip_literal_never_matches_an_entry_even_an_equal_one() -> None:
    assert smtp_host_allowed("10.0.0.5", ["10.0.0.5"]) is False


def test_the_port_list_is_a_closed_list() -> None:
    assert DEFAULT_SMTP_PORTS == (25, 465, 587, 2525)
    assert smtp_port_allowed(587) is True
    assert smtp_port_allowed(1025) is False
    assert smtp_port_allowed(2525, DEFAULT_SMTP_PORTS)
    assert not smtp_port_allowed(2524)
    assert smtp_port_allowed(1025, [1025]) is True
