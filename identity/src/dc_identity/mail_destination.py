"""The save-time check of an SMTP destination: the same rules mail applies at every send.

A host an admin types is untrusted, so identity refuses an unusable one early, with an answer that
names no rule: the port must be on mail's port allow-list, the host must pass mail's optional host
allow-list, and the host must resolve to addresses that are all allowed (an IP literal is judged
as it is, without a lookup). The rules and address checks are the ones in ``dc_core.mail`` that the
mail service uses, so the two cannot drift; the allow-lists come from mail's About. The mail
service checks again before every send, because DNS can change after the save.

Every host refusal is the same message, whatever the cause (not on the list, does not resolve,
resolves to a refused address), and neither the host nor an address is ever echoed or logged.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final

from dc_core.mail import denied_address, smtp_host_allowed, smtp_port_allowed
from dc_core.problems import ProblemError

HOST_REFUSED: Final = "This host could not be used."
PORT_REFUSED: Final = "This port is not allowed."
LOOKUP_TIMEOUT_S: Final = 5.0

# What ``loop.getaddrinfo`` answers: (family, type, proto, canonname, sockaddr).
type Resolver = Callable[[str, int], Awaitable[Sequence[tuple[Any, Any, Any, Any, Any]]]]


async def _system_resolver(host: str, port: int) -> Sequence[tuple[Any, Any, Any, Any, Any]]:
    return await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)


def _refused(pointer: str, detail: str) -> ProblemError:
    return ProblemError(
        422,
        "validation-error",
        "Unprocessable Content",
        detail,
        errors=[{"pointer": pointer, "detail": detail}],
    )


async def _host_usable(
    host: str, port: int, allowed_hosts: Sequence[str] | None, resolver: Resolver
) -> bool:
    if not smtp_host_allowed(host, allowed_hosts):
        return False
    literal = host.strip()
    try:
        ipaddress.ip_address(literal)
    except ValueError:
        pass
    else:
        return not denied_address(literal)
    try:
        answers = await asyncio.wait_for(resolver(host, port), LOOKUP_TIMEOUT_S)
    except OSError, TimeoutError:
        return False
    addresses = {str(answer[4][0]) for answer in answers}
    return bool(addresses) and not any(denied_address(address) for address in addresses)


async def check_smtp_destination(
    *,
    host: str,
    port: int,
    check_host: bool,
    check_port: bool,
    allowed_hosts: Sequence[str] | None,
    allowed_ports: Sequence[int],
    resolver: Resolver | None = None,
) -> None:
    """422 with a fixed message at ``/body/values/smtp/port`` or ``.../host``, else nothing.

    ``check_port`` and ``check_host`` say which of the two the save changes; one that is unchanged
    is not checked again (an expiry-only or user-name-only save never resolves the stored host).
    """
    if check_port and not smtp_port_allowed(port, allowed_ports):
        raise _refused("/body/values/smtp/port", PORT_REFUSED)
    if check_host and not await _host_usable(
        host, port, allowed_hosts, resolver or _system_resolver
    ):
        raise _refused("/body/values/smtp/host", HOST_REFUSED)
