"""Wire contract of the mail service (D-105), shared by the service and its callers.

The mail service turns "send this text to these addresses" into one SMTP message. The request
model is deliberately narrow: no sender, no Bcc, no headers, plain text only. Every validator
raises a fixed message, so a rejected request never echoes what was submitted (the platform's 422
body carries only the location and the validator message).
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from dc_core.netguard import embedded_ipv4, parse_address

MAIL_SEND_PATH = "/internal/v1/mail/send"
MAX_MAIL_RECIPIENTS = 20
MAX_MAIL_BODY_BYTES = 65536
MAX_ADDRESS_CHARS = 320
MAX_SUBJECT_CHARS = 200
MAX_TEXT_CHARS = 20000

_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
# Local part 1..64 characters (dot-separated atoms, no quoting, no whitespace), then a dotted
# domain of at least two letter/digit/hyphen labels. The 320 character total is checked separately.
EMAIL_ADDRESS_RE = re.compile(rf"(?=[^@]{{1,64}}@){_ATOM}(?:\.{_ATOM})*@{_LABEL}(?:\.{_LABEL})+")

# C0 controls and DEL. Tab, CR and LF are allowed in the text only.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_TEXT_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _check_address(value: str) -> str:
    if (
        len(value) > MAX_ADDRESS_CHARS
        or _CONTROL_RE.search(value)
        or EMAIL_ADDRESS_RE.fullmatch(value) is None
    ):
        raise ValueError("Not a valid email address.")
    return value


class MailSendIn(BaseModel):
    """What a caller may ask for: recipients, a subject and a plain-text body. Nothing else."""

    model_config = ConfigDict(extra="forbid")

    to: Annotated[list[str], Field(min_length=1, max_length=MAX_MAIL_RECIPIENTS)]
    subject: Annotated[str, StringConstraints(min_length=1, max_length=MAX_SUBJECT_CHARS)]
    text: Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT_CHARS)]

    @field_validator("to")
    @classmethod
    def _addresses(cls, value: list[str]) -> list[str]:
        for address in value:
            _check_address(address)
        return value

    @field_validator("subject")
    @classmethod
    def _subject(cls, value: str) -> str:
        if _CONTROL_RE.search(value):
            raise ValueError("The subject must not contain control characters.")
        return value

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        if _TEXT_CONTROL_RE.search(value):
            raise ValueError("The text must not contain control characters.")
        return value


class MailSendOut(BaseModel):
    """Recipients the SMTP server took and recipients it refused (a partial send is still 200).

    ``refused`` counts every refusal; ``deferred`` is the temporary (4xx) part of it.
    """

    accepted: int
    refused: int
    # Of the refused, how many were temporary (SMTP 4xx: greylisting, mailbox full). A caller that
    # retries should treat these as not delivered. Defaults to 0 so an older answer still parses.
    deferred: int = 0


# --- admin-managed transport: what identity serves and mail reports back -------------------------

MAIL_CONFIG_PATH = "/internal/v1/settings/mail"
MAIL_STATUS_PATH = "/internal/v1/settings/mail/status"

# The closed vocabulary of delivery outcomes. A code never carries server text, an address or any
# part of a secret; callers trust only these values.
MailOutcome = Literal[
    "accepted",
    "connection-failed",
    "tls-failed",
    "tls-required",
    "credentials-rejected",
    "recipient-refused",
    "recipient-deferred",
    "server-rejected",
    "server-busy",
    "incomplete",
    "secret-unreadable",
    "config-unavailable",
    "smtp-not-configured",
    "graph-token-refused",
    "graph-forbidden",
    "graph-throttled",
    "graph-unreachable",
    "graph-error",
]
MAIL_FAILURE_CODES: frozenset[str] = frozenset(get_args(MailOutcome)) - {"accepted"}


class MailSecretEnvelope(BaseModel):
    """One sealed secret as stored by identity and opened by mail (``dc_core.secret_box``)."""

    model_config = ConfigDict(extra="forbid")

    v: Literal[1]
    kid: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
    ct: Annotated[str, StringConstraints(max_length=600)]


class MailSmtpConfig(BaseModel):
    """The SMTP destination of the stored setup (already normalised by identity)."""

    host: str
    port: int
    tls: Literal["starttls", "implicit"]
    username: str


class MailGraphConfig(BaseModel):
    """The Microsoft Graph destination of the stored setup."""

    tenant_id: str
    client_id: str
    mailbox: str


class MailTransportConfigOut(BaseModel):
    """What identity's internal route hands the mail service: the stored setup and the active
    provider's sealed secret. ``provider`` is None when nothing is stored."""

    revision: int
    provider: Literal["smtp", "graph"] | None = None
    smtp: MailSmtpConfig | None = None
    graph: MailGraphConfig | None = None
    secret: MailSecretEnvelope | None = None


class MailStatusIn(BaseModel):
    """The write-back of mail's last send result: an outcome code, nothing else."""

    model_config = ConfigDict(extra="forbid")

    outcome: MailOutcome


# --- where an admin-set SMTP server may be: the checks identity runs at save time and mail runs
# --- again at every send --------------------------------------------------------------------------

DEFAULT_SMTP_PORTS: tuple[int, ...] = (25, 465, 587, 2525)
_THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")


def smtp_port_allowed(port: int, allowed: Sequence[int] = DEFAULT_SMTP_PORTS) -> bool:
    """Is ``port`` on the port allow-list? The list always applies to an admin-set host."""
    return port in allowed


def smtp_host_allowed(host: str, patterns: Sequence[str] | None) -> bool:
    """Does ``host`` pass the optional host allow-list?

    ``None`` or an empty list means any host or address is allowed (the opposite of the webhook
    allow-list, where an empty list allows nothing). Otherwise the host must equal an entry or,
    for a ``*.example.com`` entry, sit at least one label below it (never ``example.com`` itself),
    ignoring case and one trailing dot. An IP literal never matches an entry.
    """
    if not patterns:
        return True
    name = host.strip().lower()
    if name.endswith("."):
        name = name[:-1]
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        return False
    for pattern in patterns:
        entry = pattern.lower()
        if entry.startswith("*."):
            if name.endswith(entry[1:]) and len(name) > len(entry) - 1:
                return True
        elif name == entry:
            return True
    return False


def _denied_v4(ip: ipaddress.IPv4Address) -> bool:
    return (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip in _THIS_NETWORK
        or ip.is_multicast
        or ip.is_reserved
    )


def denied_address(address: str) -> bool:
    """Is ``address`` one no mail server of this platform may be reached at?

    Refused: loopback, link-local (169.254.169.254 included), unspecified, ``0.0.0.0/8``,
    multicast, reserved (``240.0.0.0/4``, broadcast included) and IPv6 site-local. An IPv6 address
    that carries an IPv4 address (IPv4-mapped, IPv4-compatible, 6to4, NAT64, Teredo; see
    ``dc_core.netguard.embedded_ipv4``) is judged by the IPv4 addresses inside it alone and refused
    when any of them is (a Teredo address by its server and its client, a local-use NAT64 address
    by every RFC 6052 layout its prefix may use). Private (RFC 1918), unique-local and shared
    (``100.64.0.0/10``) addresses are allowed because company relays use them. Anything that does
    not parse is refused.
    """
    ip = parse_address(address)
    if ip is None:
        return True
    if isinstance(ip, ipaddress.IPv4Address):
        return _denied_v4(ip)
    embedded = embedded_ipv4(ip)
    if embedded:
        # The embedded address decides: the IPv6 wrapper (``::/8`` is reserved) says nothing about
        # where the address really leads.
        return any(_denied_v4(inner) for inner in embedded)
    return (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_site_local
    )
