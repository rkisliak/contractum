"""Parse a ``--source`` URL into its non-secret parts.

The text is split with ``urllib.parse`` and checked here; it is never handed to a driver as a
string (a malformed URL string can be echoed back, password included, in a driver error). A
password in the URL, or a query key that looks like a secret, is refused: the password comes from
the ``CONTRACTUM_SOURCE_PASSWORD`` environment variable instead.
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass

from contractum.errors import UsageError

_SCHEMES = {"postgresql": "postgres", "postgres": "postgres"}
_DEFAULT_PORTS = {"postgres": 5432}
_SECRET_WORDS = ("password", "passwd", "pwd", "secret", "token", "key", "passphrase")
_ENV_HINT = "put the password in the CONTRACTUM_SOURCE_PASSWORD environment variable"
_URL_HINT = "use a URL such as postgresql://USER@HOST:5432/DATABASE"


@dataclass(frozen=True)
class SourceSpec:
    """The parts of a source URL. It holds no secret, so it may be shown and logged."""

    kind: str
    host: str
    port: int
    database: str
    username: str | None


def parse_source(text: str) -> SourceSpec:
    """The parts of ``text``, a ``postgresql://`` (or ``postgres://``) URL.

    Raises ``UsageError`` for an empty or malformed URL, an unsupported scheme, a password in the
    URL, any query option or fragment, and control characters. The message never repeats the
    URL, so a mistyped secret is not printed.
    """
    if not text.strip():
        raise UsageError("--source is empty", hint=_URL_HINT)
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise UsageError("--source contains a control character", hint=_URL_HINT)
    if "://" not in text:
        raise UsageError("--source must be a database URL", hint=_URL_HINT)
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
    except ValueError:
        raise UsageError("--source is not a valid URL", hint=_URL_HINT) from None
    kind = _SCHEMES.get(parts.scheme.lower())
    if kind is None:
        raise UsageError("--source names a database kind that is not supported", hint=_URL_HINT)
    if parts.password is not None:
        raise UsageError("a password in --source is refused", hint=_ENV_HINT)
    _check_query(parts.query)
    if parts.fragment:
        raise UsageError("--source must not have a #fragment", hint=_URL_HINT)
    if not parts.hostname:
        raise UsageError("--source has no host", hint=_URL_HINT)
    database = urllib.parse.unquote(parts.path.removeprefix("/"))
    if not database or "/" in database:
        raise UsageError("--source must name exactly one database in its path", hint=_URL_HINT)
    username = urllib.parse.unquote(parts.username) if parts.username else None
    return SourceSpec(
        kind=kind,
        host=parts.hostname,
        port=port if port is not None else _DEFAULT_PORTS[kind],
        database=database,
        username=username,
    )


def _check_query(query: str) -> None:
    if not query:
        return
    keys = [key for key, _ in urllib.parse.parse_qsl(query, keep_blank_values=True)]
    if any(word in key.lower() for key in keys for word in _SECRET_WORDS):
        raise UsageError("a secret in the --source query is refused", hint=_ENV_HINT)
    raise UsageError("--source takes no query options", hint=_URL_HINT)


__all__ = ["SourceSpec", "parse_source"]
