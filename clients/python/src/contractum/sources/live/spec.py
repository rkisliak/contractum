"""Parse ``--source`` (a database URL or a saved profile name) and table names into parts.

The source text is split with ``urllib.parse`` and checked here; it is never handed to a driver
as a string (a malformed URL string can be echoed back, password included, in a driver error).
A password in the URL, or a query key or profile key that looks like a secret, is refused with
the environment variable and the OS keyring entry to use instead. Every query key must be one
the kind knows, so a typo never silently turns a safety default off.

``split_name`` is the one splitter for ``--table`` and a contract's ``physicalName``: at most
three dot-separated parts (double quotes, backticks or brackets keep a dot inside a part), each
at most 128 characters, and no control or invisible formatting character anywhere.
"""

from __future__ import annotations

import re
import unicodedata
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING

from contractum._profiles_file import PROFILE_NAME
from contractum.errors import UsageError

if TYPE_CHECKING:
    from contractum.sources.live.profiles import SourceProfile

KINDS: tuple[str, ...] = ("postgres", "sqlserver", "snowflake", "databricks")
KEYRING_SERVICE = "contractum-source"
"""The OS keyring service that holds source secrets; the SDK only reads it."""
MAX_NAME_PARTS = 3
MAX_PART_CHARS = 128

_SCHEMES = {
    "postgresql": "postgres",
    "postgres": "postgres",
    "sqlserver": "sqlserver",
    "snowflake": "snowflake",
    "databricks": "databricks",
}
_DEFAULT_PORTS: dict[str, int | None] = {
    "postgres": 5432,
    "sqlserver": 1433,
    "snowflake": None,
    "databricks": None,
}

# The parts each kind takes, from a URL or a saved profile. The URL carries the structural ones
# (host, port, path, user); every other one is a query key.
_STRUCTURE = frozenset({"host", "port", "database", "catalog", "schema", "account", "username"})
_FIELDS: dict[str, frozenset[str]] = {
    "postgres": frozenset({"host", "port", "database", "username", "sslmode", "sslrootcert"}),
    "sqlserver": frozenset(
        {
            "host",
            "port",
            "database",
            "username",
            "auth",
            "tenant_id",
            "client_id",
            "trust_server_certificate",
        }
    ),
    "snowflake": frozenset(
        {"account", "database", "schema", "username", "warehouse", "role", "auth"}
        | {"private_key_file"}
    ),
    "databricks": frozenset({"host", "catalog", "schema", "http_path", "auth", "client_id"}),
}
_REQUIRED: dict[str, tuple[str, ...]] = {
    "postgres": ("host", "database"),
    "sqlserver": ("host", "database"),
    "snowflake": ("account", "database"),
    "databricks": ("catalog",),
}
QUERY_KEYS: dict[str, frozenset[str]] = {
    kind: names - _STRUCTURE for kind, names in _FIELDS.items()
}
"""The query keys each kind accepts; any other key is refused."""

_NON_SECRET = frozenset().union(*QUERY_KEYS.values())
_AUTH: dict[str, frozenset[str]] = {
    "sqlserver": frozenset({"sql", "entra-sp", "entra-default"}),
    "snowflake": frozenset({"keypair", "pat"}),
    "databricks": frozenset({"pat", "m2m"}),
}
_SSLMODES = frozenset({"disable", "allow", "prefer", "require", "verify-ca", "verify-full"})
_TRUE = frozenset({"true", "yes", "1"})
_FALSE = frozenset({"false", "no", "0"})

# Secret-looking words, the most specific first: the first word found picks the variable named
# in the refusal. Variable names are built at run time from a prefix and a suffix.
_SECRET_WORDS: tuple[tuple[str, str], ...] = (
    ("passphrase", "KEY_PASSPHRASE"),
    ("secret", "CLIENT_SECRET"),
    ("token", "TOKEN"),
    ("password", "PASSWORD"),
    ("passwd", "PASSWORD"),
    ("pwd", "PASSWORD"),
    ("key", "TOKEN"),
)
_ENV_PREFIX = "CONTRACTUM_SOURCE_"
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_URL_HINT = "use a URL such as postgresql://USER@HOST:5432/DATABASE or a saved source profile name"
_QUOTES = {'"': '"', "`": "`", "[": "]"}
_HOST = re.compile(r"[A-Za-z0-9._:-]{1,253}")


@dataclass(frozen=True)
class TlsOptions:
    """Transport-security settings given in the URL or profile; None means not given."""

    sslmode: str | None = None
    sslrootcert: str | None = None
    trust_server_certificate: bool | None = None


@dataclass(frozen=True)
class SourceSpec:
    """The parts of a source. It holds no secret, so it may be shown and logged.

    ``host`` is None for Snowflake (``account`` names it) and for ``databricks:///CATALOG/SCHEMA``,
    which means the Spark session of the Databricks runtime the code runs in. ``profile`` is the
    saved profile the parts came from, or None for a URL.
    """

    kind: str
    host: str | None = None
    port: int | None = None
    database: str | None = None
    catalog: str | None = None
    schema: str | None = None
    warehouse: str | None = None
    http_path: str | None = None
    account: str | None = None
    username: str | None = None
    auth: str | None = None
    role: str | None = None
    private_key_file: str | None = None
    tenant_id: str | None = None
    client_id: str | None = None
    tls: TlsOptions = field(default_factory=TlsOptions)
    profile: str | None = None


def source_variable(suffix: str, profile: str | None = None) -> str:
    """The environment variable of one secret: ``CONTRACTUM_SOURCE_<SUFFIX>`` for a URL, and
    ``CONTRACTUM_SOURCE_<NAME>_<SUFFIX>`` for a saved profile (upper case, ``-`` becomes ``_``).
    """
    if profile is None:
        return _ENV_PREFIX + suffix
    return f"{_ENV_PREFIX}{profile.upper().replace('-', '_')}_{suffix}"


def secret_variable(key: str, profile: str | None = None) -> str | None:
    """The environment variable for a secret-looking ``key``, or None when it looks harmless."""
    lowered = key.lower()
    for word, suffix in _SECRET_WORDS:
        if word in lowered:
            return source_variable(suffix, profile)
    return None


def secret_hint(variable: str, *, profile: str | None = None) -> str:
    """How to give a secret instead of writing it into a URL or profile: the environment
    variable, or the OS keyring entry (service ``contractum-source``, user = the profile name).
    """
    entry = f"service {KEYRING_SERVICE}" + (f", user {profile}" if profile is not None else "")
    return f"put it in the {variable} environment variable or in the OS keyring ({entry})"


def looks_secret(key: str) -> bool:
    """Whether ``key`` names a secret: a secret word in a key no kind accepts as non-secret."""
    return key not in _NON_SECRET and secret_variable(key) is not None


def has_unsafe_character(text: str) -> bool:
    """NUL, other control, invisible formatting, surrogate or line-separator characters."""
    return any(unicodedata.category(char) in _UNSAFE_CATEGORIES for char in text)


def parse_source(text: str, *, profiles: Mapping[str, SourceProfile] | None = None) -> SourceSpec:
    """The parts of ``text``: a database URL, or the name of a saved ``[sources.NAME]`` profile.

    ``profiles`` defaults to the profiles in the profiles file (read only for a profile name).
    Raises ``UsageError`` for an empty or malformed source, an unsupported scheme, a password in
    the URL, a secret-looking or unknown query key, and control characters; a broken profiles
    file is a ``ConfigError``. The message never repeats the URL, so a mistyped secret is not
    printed.
    """
    if not text.strip():
        raise UsageError("--source is empty", hint=_URL_HINT)
    if has_unsafe_character(text):
        raise UsageError("--source contains a control or formatting character", hint=_URL_HINT)
    if "://" not in text:
        return _from_profile_name(text, profiles)
    return _from_url(text)


def split_name(text: str) -> tuple[str, ...]:
    """The 1 to 3 parts of a table name such as ``orders``, ``sales.orders`` or ``"a.b".c``.

    A part may be quoted with double quotes, backticks or brackets to keep a dot in it; a doubled
    closing quote inside stands for one. Raises ``UsageError`` for an empty name or part, more
    than three parts, a part longer than 128 characters, a stray or unclosed quote, and any
    control or invisible formatting character (such as U+202E).
    """
    if not text.strip():
        raise UsageError("the table name is empty", hint="pass --table NAME")
    if has_unsafe_character(text):
        raise UsageError(
            f"the table name {text!r} contains a control or formatting character",
            hint="table names are refused before anything is sent to the database",
        )
    parts = _split_parts(text)
    if len(parts) > MAX_NAME_PARTS:
        raise UsageError(
            f"the table name {text!r} has more than {MAX_NAME_PARTS} parts",
            hint="use TABLE, SCHEMA.TABLE or DATABASE.SCHEMA.TABLE",
        )
    if any(not part.strip() for part in parts):
        raise UsageError(f"the table name {text!r} has an empty part")
    if any(len(part) > MAX_PART_CHARS for part in parts):
        raise UsageError(
            f"a part of the table name {text[:40]!r}... is longer than {MAX_PART_CHARS} characters"
        )
    return tuple(parts)


def _plain_part(text: str, start: int) -> tuple[str, int]:
    """The unquoted part from ``start`` to the next "." or the end, and the index after it."""
    end = text.find(".", start)
    end = len(text) if end < 0 else end
    part = text[start:end]
    if any(char in part for char in '"`[]'):
        raise UsageError(f"the table name {text!r} has a quote inside a part")
    return part, end


def _split_parts(text: str) -> list[str]:
    parts: list[str] = []
    index, length = 0, len(text)
    while True:
        opener = text[index] if index < length else ""
        if opener in _QUOTES:
            part, index = _quoted_part(text, index + 1, _QUOTES[opener])
        else:
            part, index = _plain_part(text, index)
        parts.append(part)
        if index >= length:
            return parts
        if text[index] != ".":
            raise UsageError(f"the table name {text!r} has text after a closing quote")
        index += 1
        if index == length:
            raise UsageError(f"the table name {text!r} has an empty part")


def _quoted_part(text: str, index: int, closer: str) -> tuple[str, int]:
    chars: list[str] = []
    while index < len(text):
        char = text[index]
        if char == closer:
            if text[index + 1 : index + 2] == closer:
                chars.append(closer)
                index += 2
                continue
            return "".join(chars), index + 1
        chars.append(char)
        index += 1
    raise UsageError(f"the table name {text!r} has an unclosed quote")


# --- URLs ------------------------------------------------------------------------------------


def _from_url(text: str) -> SourceSpec:
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        raise UsageError("--source is not a valid URL", hint=_URL_HINT) from None
    kind = _SCHEMES.get(parts.scheme.lower())
    if kind is None:
        raise UsageError("--source names a database kind that is not supported", hint=_URL_HINT)
    if parts.password is not None:
        raise UsageError("a password in --source is refused", hint=secret_hint(_password_var()))
    values: dict[str, object] = dict(_query(kind, parts.query))
    if parts.fragment:
        raise UsageError("--source must not have a #fragment", hint=_URL_HINT)
    port = _url_port(parts)
    if port is not None:
        values["port"] = port
    if parts.username:
        values["username"] = _decoded(urllib.parse.unquote(parts.username), "user name")
    host = parts.hostname
    if host and not _HOST.fullmatch(host):
        raise UsageError("the host of --source is not a host name or IP address", hint=_URL_HINT)
    if host:
        values["account" if kind == "snowflake" else "host"] = host
    segments = parts.path.split("/")[1:]
    path = [_decoded(urllib.parse.unquote(segment), "path") for segment in segments]
    if parts.path and not all(path):
        raise UsageError("--source has an empty part in its path", hint=_URL_HINT)
    values.update(_path_parts(kind, path))
    return _build(kind, values, profile=None)


def _password_var() -> str:
    return _ENV_PREFIX + "PASSWORD"


def _query(kind: str, query: str) -> list[tuple[str, str]]:
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    for key, _ in pairs:
        if looks_secret(key):
            variable = secret_variable(key) or _password_var()
            raise UsageError(
                "a secret in the --source query is refused", hint=secret_hint(variable)
            )
    seen: set[str] = set()
    for key, value in pairs:
        if key not in QUERY_KEYS[kind]:
            allowed = ", ".join(sorted(QUERY_KEYS[kind])) or "none"
            raise UsageError(
                f"--source has a query key {_shown(key)} that a {kind} source does not take",
                hint=f"query keys for {kind}: {allowed}",
            )
        if key in seen:
            raise UsageError(f"--source has the query key {key!r} twice")
        seen.add(key)
        if not value.strip():
            raise UsageError(f"the --source query key {key!r} has no value")
        _decoded(value, f"query key {key!r}")
    return pairs


def _shown(key: str) -> str:
    """A query key for a message: short keys as written, long ones cut (they may be pastes)."""
    return repr(key) if len(key) <= 40 else repr(key[:40] + "...")


def _url_port(parts: urllib.parse.SplitResult) -> int | None:
    try:
        port = parts.port
    except ValueError:
        port = 0
    if port == 0:
        raise UsageError("the --source port must be a number from 1 to 65535", hint=_URL_HINT)
    return port


def _decoded(value: str, where: str) -> str:
    if has_unsafe_character(value):
        raise UsageError(f"the {where} of --source contains a control or formatting character")
    return value


def _path_parts(kind: str, path: list[str]) -> dict[str, str]:
    if kind in ("postgres", "sqlserver"):
        if len(path) != 1:
            raise UsageError("--source must name exactly one database in its path", hint=_URL_HINT)
        return {"database": path[0]}
    first = "catalog" if kind == "databricks" else "database"
    if not 1 <= len(path) <= 2:
        raise UsageError(
            f"a {kind} source names {first.upper()} or {first.upper()}/SCHEMA in its path",
            hint=_URL_HINT,
        )
    return dict(zip((first, "schema"), path, strict=False))


# --- saved profiles --------------------------------------------------------------------------


def _from_profile_name(name: str, profiles: Mapping[str, SourceProfile] | None) -> SourceSpec:
    if not PROFILE_NAME.fullmatch(name):
        raise UsageError(
            "--source must be a database URL or a saved source profile name",
            hint=_URL_HINT,
        )
    if profiles is None:
        from contractum.sources.live.profiles import load_source_profiles

        profiles = load_source_profiles()
    profile = profiles.get(name)
    if profile is None:
        raise UsageError(
            f"there is no saved source profile named {name!r}",
            hint=f"add a [sources.{name}] table to the profiles file, or pass a database URL",
        )
    values = {
        item.name: getattr(profile, item.name)
        for item in fields(profile)
        if getattr(profile, item.name) is not None
    }
    kind = str(values.pop("kind"))
    return _build(kind, values, profile=name)


# --- building and checking a spec ------------------------------------------------------------


def _build(kind: str, values: Mapping[str, object], *, profile: str | None) -> SourceSpec:
    where = f"source profile {profile!r}" if profile is not None else "--source"
    for key in values:
        if key not in _FIELDS[kind]:
            raise UsageError(f"{where} sets {key!r}, which a {kind} source does not take")
    missing = [key for key in _REQUIRED[kind] if not values.get(key)]
    if missing:
        raise UsageError(f"{where} has no {missing[0]}", hint=_URL_HINT)
    text = {key: str(value) for key, value in values.items() if isinstance(value, str)}
    auth = text.get("auth")
    if auth is not None and auth not in _AUTH.get(kind, frozenset()):
        allowed = ", ".join(sorted(_AUTH.get(kind, frozenset())))
        raise UsageError(f"{where} sets auth={auth!r}", hint=f"auth for {kind}: {allowed}")
    sslmode = text.get("sslmode")
    if sslmode is not None and sslmode not in _SSLMODES:
        raise UsageError(
            f"{where} sets sslmode={sslmode!r}", hint=f"sslmode: {', '.join(sorted(_SSLMODES))}"
        )
    key_file = text.get("private_key_file")
    if key_file is not None and "-----BEGIN" in key_file:
        raise UsageError(
            f"{where} holds a key, not a key file path",
            hint="give the path of the key file in private_key_file",
        )
    if kind == "databricks" and "host" not in values:
        given = sorted(set(values) & {"http_path", "auth", "client_id"})
        if given:
            raise UsageError(
                f"{where} has no host, so it means the running Databricks Spark session, "
                f"which takes no {given[0]}",
                hint="add the workspace host, or drop the connection keys",
            )
    port = values.get("port", _DEFAULT_PORTS[kind])
    return SourceSpec(
        kind=kind,
        host=text.get("host"),
        port=_checked_port(port, where),
        database=text.get("database"),
        catalog=text.get("catalog"),
        schema=text.get("schema"),
        warehouse=text.get("warehouse"),
        http_path=text.get("http_path"),
        account=text.get("account"),
        username=text.get("username"),
        auth=auth,
        role=text.get("role"),
        private_key_file=key_file,
        tenant_id=text.get("tenant_id"),
        client_id=text.get("client_id"),
        tls=TlsOptions(
            sslmode=sslmode,
            sslrootcert=text.get("sslrootcert"),
            trust_server_certificate=_flag(values.get("trust_server_certificate"), where),
        ),
        profile=profile,
    )


def _checked_port(port: object, where: str) -> int | None:
    if port is None:
        return None
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise UsageError(f"the port of {where} must be a number from 1 to 65535")
    return port


def _flag(value: object, where: str) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    lowered = str(value).lower()
    if lowered in _TRUE | _FALSE:
        return lowered in _TRUE
    raise UsageError(f"trust_server_certificate of {where} must be true or false")


__all__ = [
    "KEYRING_SERVICE",
    "KINDS",
    "MAX_NAME_PARTS",
    "MAX_PART_CHARS",
    "QUERY_KEYS",
    "SourceSpec",
    "TlsOptions",
    "has_unsafe_character",
    "looks_secret",
    "parse_source",
    "secret_hint",
    "secret_variable",
    "source_variable",
    "split_name",
]
