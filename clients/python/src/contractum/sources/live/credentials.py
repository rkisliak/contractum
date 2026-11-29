"""Where the secrets of a live source come from: the environment, then the OS keyring.

For a saved profile the variables are ``CONTRACTUM_SOURCE_<NAME>_PASSWORD``, ``_TOKEN``,
``_CLIENT_SECRET`` and ``_KEY_PASSPHRASE`` (the profile name in upper case, ``-`` as ``_``); for a
URL they are ``CONTRACTUM_SOURCE_PASSWORD`` and so on. A profile never uses the URL variables, so
the password meant for one database is never sent to another.

When the environment does not give the secret the source's sign-in needs, the OS keyring entry
of service ``contractum-source`` is read: user name = the profile name, or
``KIND://USER@HOST:PORT/DATABASE`` for a URL. The SDK only reads the keyring, never writes it,
and reads no file. ``CONTRACTUM_KEYRING=0`` turns the keyring off; a keyring that cannot be used
(none installed, or a plaintext or null backend) is skipped, never replaced by a file.

Every value is registered with the connection's ``Redactor`` the moment it is loaded. Driver
variables such as ``PGPASSWORD`` are never read here and never written to ``os.environ``. The one
exception is a sign-in whose library reads its own variables (SQL Server ``auth=entra-default``:
the default Azure credential reads ``AZURE_CLIENT_SECRET`` and the like): those values are only
registered with the redactor, so a library error that repeats one is masked.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import Any

from contractum.sources.live.redact import Redactor
from contractum.sources.live.spec import KEYRING_SERVICE, SourceSpec, source_variable

ENV_KEYRING = "CONTRACTUM_KEYRING"

# SecretValues field -> the suffix of its environment variable.
_SUFFIXES: dict[str, str] = {
    "password": "PASSWORD",
    "token": "TOKEN",
    "client_secret": "CLIENT_SECRET",
    "key_passphrase": "KEY_PASSPHRASE",
}
# The secret a kind's sign-in method needs; it is the one a keyring entry holds.
_KEYRING_FIELD: dict[tuple[str, str | None], str | None] = {
    ("postgres", None): "password",
    ("sqlserver", None): "password",
    ("sqlserver", "sql"): "password",
    ("sqlserver", "entra-sp"): "client_secret",
    ("sqlserver", "entra-default"): None,
    ("snowflake", "keypair"): "key_passphrase",
    ("snowflake", "pat"): "token",
    ("databricks", "pat"): "token",
    ("databricks", "m2m"): "client_secret",
}
# Sign-ins whose own library reads secrets from the environment: (kind, auth) -> variables.
_LIBRARY_SECRETS: dict[tuple[str, str | None], tuple[str, ...]] = {
    ("sqlserver", "entra-default"): (
        "AZURE_CLIENT_SECRET",
        "AZURE_CLIENT_CERTIFICATE_PASSWORD",
        "AZURE_PASSWORD",
    ),
}
_UNUSABLE_BACKEND_MODULES = ("keyring.backends.fail", "keyring.backends.null", "keyrings.alt")


@dataclass(frozen=True)
class SecretValues:
    """The secrets of one source; None means not given. ``repr`` never shows a value."""

    password: str | None = field(default=None, repr=False)
    token: str | None = field(default=None, repr=False)
    client_secret: str | None = field(default=None, repr=False)
    key_passphrase: str | None = field(default=None, repr=False)

    def __repr__(self) -> str:
        given = [item.name for item in fields(self) if getattr(self, item.name) is not None]
        return f"SecretValues(given={given})"


def secret_variable_of(spec: SourceSpec, name: str) -> str:
    """The environment variable of the secret ``name`` (a ``SecretValues`` field) of ``spec``."""
    return source_variable(_SUFFIXES[name], spec.profile)


def keyring_field(spec: SourceSpec) -> str | None:
    """The ``SecretValues`` field a keyring entry fills for ``spec``, or None when none does."""
    return _KEYRING_FIELD.get((spec.kind, spec.auth))


def keyring_user(spec: SourceSpec) -> str:
    """The keyring user name of ``spec``: the profile name, or ``KIND://USER@HOST:PORT/DB``."""
    if spec.profile is not None:
        return spec.profile
    user = f"{spec.username}@" if spec.username else ""
    host = spec.host or spec.account or ""
    port = f":{spec.port}" if spec.port is not None else ""
    database = spec.database or spec.catalog or ""
    return f"{spec.kind}://{user}{host}{port}/{database}"


def keyring_enabled(env: Mapping[str, str] | None = None) -> bool:
    """False when ``CONTRACTUM_KEYRING=0`` turns the keyring off."""
    environ = os.environ if env is None else env
    return environ.get(ENV_KEYRING, "").strip() != "0"


def missing_secret_hint(
    spec: SourceSpec, *, env: Mapping[str, str] | None = None, backend: Any = None
) -> str:
    """How to give the secret ``spec`` signs in with: its environment variable, and the keyring
    entry when the keyring is on and usable."""
    name = keyring_field(spec) or "password"
    hint = f"set {secret_variable_of(spec, name)}"
    if keyring_enabled(env) and _usable_backend(backend) is not None:
        entry = f"service {KEYRING_SERVICE}, user {keyring_user(spec)}"
        hint += f" or store it in the OS keyring ({entry})"
    return hint


def resolve_secrets(
    spec: SourceSpec,
    redactor: Redactor,
    *,
    env: Mapping[str, str] | None = None,
    backend: Any = None,
) -> SecretValues:
    """The secrets of ``spec`` from the environment, then the keyring, each registered with
    ``redactor`` as it loads. ``backend`` replaces the OS keyring (tests)."""
    environ = os.environ if env is None else env
    values: dict[str, str | None] = {}
    for name in _SUFFIXES:
        value = environ.get(secret_variable_of(spec, name)) or None
        redactor.register(value)
        values[name] = value
    for variable in _LIBRARY_SECRETS.get((spec.kind, spec.auth), ()):
        redactor.register(environ.get(variable) or None)
    wanted = keyring_field(spec)
    if wanted is not None and values[wanted] is None and keyring_enabled(environ):
        value = _from_keyring(keyring_user(spec), backend)
        redactor.register(value)
        values[wanted] = value
    return SecretValues(**values)


def _usable_backend(backend: Any) -> Any:
    """``backend`` or the OS keyring, or None when it is a fail, null or plaintext backend."""
    import keyring

    chosen = backend if backend is not None else keyring.get_keyring()
    if type(chosen).__module__.startswith(_UNUSABLE_BACKEND_MODULES):
        return None
    return chosen


def _from_keyring(user: str, backend: Any) -> str | None:
    from keyring.errors import KeyringError

    chosen = _usable_backend(backend)
    if chosen is None:
        return None
    try:
        value = chosen.get_password(KEYRING_SERVICE, user)
    except KeyringError:
        return None
    return value if isinstance(value, str) and value else None


__all__ = [
    "ENV_KEYRING",
    "SecretValues",
    "keyring_enabled",
    "keyring_field",
    "keyring_user",
    "missing_secret_hint",
    "resolve_secrets",
    "secret_variable_of",
]
