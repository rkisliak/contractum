"""Shared building blocks of the destination-address guards (mail servers, webhook targets).

Both guards ask the same first question: which IPv4 address does an IPv6 address really lead to?
A translation form (IPv4-mapped, 6to4, NAT64, Teredo) can carry a loopback, link-local or private
IPv4 address inside a wrapper that looks harmless. The unfolding lives here once, so the guards can
never disagree about it. What counts as forbidden stays each guard's own policy: the mail guard
allows private ranges (company relays), the webhook guard allows only globally routable addresses.
"""

from __future__ import annotations

import ipaddress

_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_USE = ipaddress.ip_network("64:ff9b:1::/48")

# Where RFC 6052 puts the IPv4 address for each translator prefix length that fits inside the
# local-use /48 (byte slices of the packed address; byte 8, bits 64 to 71, is always skipped).
# A /32 or /40 prefix cannot sit inside a /48, so those layouts never apply here.
_NAT64_LOCAL_USE_LAYOUTS: tuple[tuple[slice, ...], ...] = (
    (slice(6, 8), slice(9, 11)),  # /48: bits 48-63 and 72-87
    (slice(7, 8), slice(9, 12)),  # /56: bits 56-63 and 72-95
    (slice(9, 13),),  # /64: bits 72-103
    (slice(12, 16),),  # /96: bits 96-127
)


def parse_address(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The IP address in ``address`` (an IPv6 zone such as ``%eth0`` is dropped), or None."""
    try:
        return ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return None


def embedded_ipv4(ip: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    """The IPv4 addresses an IPv6 address carries inside it, so a translation form cannot hide one.

    IPv4-mapped (``::ffff:a.b.c.d``), IPv4-compatible (``::a.b.c.d``), 6to4 (``2002::/16``, the
    address after the prefix), NAT64 (``64:ff9b::/96``, the last 32 bits) and Teredo (``2001::/32``,
    both the server and the client address). A plain IPv6 address carries none.

    The local-use NAT64 block ``64:ff9b:1::/48`` (RFC 8215) lets the operator pick a translator
    prefix of /48, /56, /64 or /96 inside it, and the platform cannot know which one is in use. So
    an address there yields the IPv4 address of every one of those RFC 6052 layouts, and a guard
    that refuses any of them refuses the address.
    """
    packed = ip.packed
    if ip.ipv4_mapped is not None:
        return [ip.ipv4_mapped]
    if 1 < int(ip) < 2**32:  # ::a.b.c.d; :: and ::1 stay as they are
        return [ipaddress.IPv4Address(int(ip))]
    if ip.sixtofour is not None:
        return [ip.sixtofour]
    if ip in _NAT64_WELL_KNOWN:
        return [ipaddress.IPv4Address(packed[12:])]
    if ip in _NAT64_LOCAL_USE:
        return list(
            dict.fromkeys(
                ipaddress.IPv4Address(b"".join(packed[part] for part in layout))
                for layout in _NAT64_LOCAL_USE_LAYOUTS
            )
        )
    if ip.teredo is not None:
        return list(ip.teredo)
    return []
