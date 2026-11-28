"""Where an admin-set SMTP server may be reached: checked again at every send.

A stored destination is chosen through the UI, so the host name is untrusted and its DNS answer
can change between the save and a send. :func:`resolve_destination` therefore resolves the name
fresh on every call (no cache), refuses the whole host when any answer is an address no mail
server may have (``dc_core.mail.denied_address``), and returns only validated addresses for the
caller to connect to. Every refusal is the one code ``connection-failed``, so a reply never tells
which rule refused. Nothing here logs, and no exception carries the host, the port or an address.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from dc_core.mail import denied_address, smtp_host_allowed, smtp_port_allowed

from dc_mail.transport import DeliveryFailed

# What ``loop.getaddrinfo`` answers: (family, type, proto, canonname, sockaddr).
type Resolver = Callable[[str, int], Awaitable[Sequence[tuple[Any, Any, Any, Any, Any]]]]


async def _system_resolver(host: str, port: int) -> Sequence[tuple[Any, Any, Any, Any, Any]]:
    return await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)


async def resolve_destination(
    host: str,
    port: int,
    *,
    allowed_hosts: Sequence[str] | None,
    allowed_ports: Sequence[int],
    resolver: Resolver | None = None,
    timeout_s: float | None = None,
) -> list[str]:
    """The validated addresses of ``host``, in resolver order, or ``DeliveryFailed``.

    The port allow-list is checked first (before any lookup), then the optional host allow-list,
    then the addresses. An IP literal is judged as it is, without a lookup. A name that does not
    resolve, resolves to nothing or does not answer within ``timeout_s`` is refused too.
    """
    if not smtp_port_allowed(port, allowed_ports) or not smtp_host_allowed(host, allowed_hosts):
        raise DeliveryFailed("connection-failed")
    literal = host.strip()
    try:
        ipaddress.ip_address(literal)
    except ValueError:
        pass
    else:
        if denied_address(literal):
            raise DeliveryFailed("connection-failed")
        return [literal]
    lookup = (resolver or _system_resolver)(host, port)
    try:
        answers = await asyncio.wait_for(lookup, timeout_s) if timeout_s else await lookup
    except OSError, TimeoutError:
        raise DeliveryFailed("connection-failed") from None
    addresses = list(dict.fromkeys(str(answer[4][0]) for answer in answers))
    if not addresses or any(denied_address(address) for address in addresses):
        raise DeliveryFailed("connection-failed")
    return addresses
