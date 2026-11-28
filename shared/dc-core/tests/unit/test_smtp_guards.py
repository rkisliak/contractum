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
    assert smtp_port_allowed(587) is True and smtp_port_allowed(1025) is False
    assert smtp_port_allowed(2525, DEFAULT_SMTP_PORTS) and not smtp_port_allowed(2524)
    assert smtp_port_allowed(1025, [1025]) is True
