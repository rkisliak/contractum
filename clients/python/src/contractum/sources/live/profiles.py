"""Saved live-source profiles: ``[sources.NAME]`` tables in the profiles file.

The tables live next to the server profiles in the same TOML file::

    [sources.prod-pg]
    kind = "postgres"
    host = "db.example.com"
    database = "shop"
    username = "analyst"
    sslmode = "verify-full"

A profile holds non-secret settings only. A key that looks like a secret (password, token,
secret, passphrase, key) is refused with the environment variable and keyring entry to use
instead, except the non-secret keys in ``SOURCE_PROFILE_KEYS`` (``private_key_file`` is a path,
``client_id`` and ``tenant_id`` are identifiers). Whether a key applies to the profile's kind
is checked when the profile is turned into a source (``spec.parse_source``).
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from contractum._profiles_file import PROFILE_NAME, config_path, read_profiles_file
from contractum.errors import ConfigError
from contractum.sources.live.spec import (
    KINDS,
    has_unsafe_character,
    looks_secret,
    secret_hint,
    secret_variable,
)


@dataclass(frozen=True)
class SourceProfile:
    """The non-secret settings of one saved source; None means not set."""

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
    sslmode: str | None = None
    sslrootcert: str | None = None
    trust_server_certificate: bool | None = None


SOURCE_PROFILE_KEYS: tuple[str, ...] = tuple(item.name for item in fields(SourceProfile))
_INT_KEYS = frozenset({"port"})
_BOOL_KEYS = frozenset({"trust_server_certificate"})


def load_source_profiles(path: Path | None = None) -> dict[str, SourceProfile]:
    """The ``[sources.NAME]`` profiles of the profiles file (``config_path()`` by default).

    A missing file or a file without a ``sources`` table has no profiles. Raises ``ConfigError``
    for an unreadable file, a bad profile name, a secret-looking or unknown key, and a value of
    the wrong type. The message never repeats a value.
    """
    target = path if path is not None else config_path()
    tables = read_profiles_file(target).get("sources", {})
    if not isinstance(tables, dict):
        raise ConfigError("sources must be a table of source tables")
    return {_checked_name(str(name)): _profile(str(name), table) for name, table in tables.items()}


def _checked_name(name: str) -> str:
    if not PROFILE_NAME.fullmatch(name):
        raise ConfigError(
            "a source profile name uses letters, digits, '-' and '_' (at most 64 characters)"
        )
    return name


def _profile(name: str, table: object) -> SourceProfile:
    if not isinstance(table, dict):
        raise ConfigError(f"source profile {name!r} must be a table")
    # Each value has the type of its field (``_checked_value`` checks it per key), which no
    # single static type of the mapping can say.
    values: dict[str, Any] = {
        _checked_key(name, str(key)): _checked_value(name, str(key), value)
        for key, value in table.items()
    }
    kind = values.get("kind")
    if kind not in KINDS:
        raise ConfigError(
            f"source profile {name!r} needs a kind", hint=f"kind is one of: {', '.join(KINDS)}"
        )
    return SourceProfile(**values)


def _checked_key(name: str, key: str) -> str:
    if looks_secret(key):
        variable = secret_variable(key, name)
        raise ConfigError(
            f"source profile {name!r} has the key {key[:40]!r}, which looks like a secret",
            hint=f"profiles never hold secrets; {secret_hint(str(variable), profile=name)}",
        )
    if key not in SOURCE_PROFILE_KEYS:
        raise ConfigError(
            f"source profile {name!r} has an unknown key {key[:40]!r}",
            hint=f"valid keys: {', '.join(SOURCE_PROFILE_KEYS)}",
        )
    return key


def _checked_value(name: str, key: str, value: object) -> str | int | bool:
    where = f"the key {key!r} of source profile {name!r}"
    if key in _INT_KEYS:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{where} must be a number")
        return value
    if key in _BOOL_KEYS:
        if not isinstance(value, bool):
            raise ConfigError(f"{where} must be true or false")
        return value
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where} must be a non-empty string")
    if has_unsafe_character(value):
        raise ConfigError(f"{where} contains a control or formatting character")
    return value


__all__ = ["SOURCE_PROFILE_KEYS", "SourceProfile", "load_source_profiles"]
