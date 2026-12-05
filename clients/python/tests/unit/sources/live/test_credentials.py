"""Source secrets: the environment, then the OS keyring (read only), each registered at once.

No test touches the real OS keyring: the autouse fixture sets ``CONTRACTUM_KEYRING=0``, and the
tests that turn it on pass an in-memory backend.
"""

from __future__ import annotations

import os
import traceback
from collections.abc import Callable
from typing import Any

import keyring
import keyring.backend
import keyring.core
import pytest
from keyring.backends import fail
from keyring.errors import KeyringError, NoKeyringError

from contractum.cli import _report_internal_error
from contractum.errors import ConfigError, SourceError
from contractum.sources.live import credentials
from contractum.sources.live.credentials import (
    SecretValues,
    keyring_field,
    keyring_user,
    missing_secret_hint,
    resolve_secrets,
)
from contractum.sources.live.redact import Redactor
from contractum.sources.live.spec import SourceSpec, parse_source

CANARY = "kr-canary-Secret-24chars"
OTHER = "env-canary-Secret-24char"
PROFILE = SourceSpec("postgres", host="db.example", port=5432, database="shop", profile="prod-pg")
URL = parse_source("postgresql://alice@db.example:5432/shop")


class MemoryKeyring(keyring.backend.KeyringBackend):
    """An in-memory keyring that records reads and refuses writes."""

    priority = 1  # type: ignore[assignment]

    def __init__(self, entries: dict[tuple[str, str], str] | None = None) -> None:
        super().__init__()
        self.entries = dict(entries or {})
        self.reads: list[tuple[str, str]] = []

    def get_password(self, service: str, username: str) -> str | None:
        self.reads.append((service, username))
        return self.entries.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        raise AssertionError("the SDK wrote to the keyring")

    def delete_password(self, service: str, username: str) -> None:
        raise AssertionError("the SDK deleted from the keyring")


class BrokenKeyring(MemoryKeyring):
    def __init__(self, error: KeyringError) -> None:
        super().__init__()
        self.error = error

    def get_password(self, service: str, username: str) -> str | None:
        raise self.error


@pytest.fixture
def keyring_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTRACTUM_KEYRING", "1")


@pytest.fixture
def os_keyring(monkeypatch: pytest.MonkeyPatch) -> MemoryKeyring:
    """An in-memory backend in place of the OS keyring, for this test only."""
    backend = MemoryKeyring({("contractum-source", "prod-pg"): CANARY})
    monkeypatch.setattr(keyring.core, "_keyring_backend", backend)
    return backend


def test_a_profile_takes_its_own_variable_and_registers_it(
    monkeypatch: pytest.MonkeyPatch, assert_no_secret: Callable[..., None]
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_PROD_PG_PASSWORD", CANARY)
    redactor = Redactor()

    secrets = resolve_secrets(PROFILE, redactor)

    assert secrets.password == CANARY
    assert redactor.clean(f"echo {CANARY}") == "echo ***"
    assert_no_secret(repr(secrets), CANARY)


def test_a_profile_never_takes_the_url_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", OTHER)
    assert resolve_secrets(PROFILE, Redactor()) == SecretValues()


def test_a_url_takes_the_plain_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    for suffix, value in (("PASSWORD", "p" * 16), ("TOKEN", "t" * 16)):
        monkeypatch.setenv(f"CONTRACTUM_SOURCE_{suffix}", value)
    monkeypatch.setenv("CONTRACTUM_SOURCE_CLIENT_SECRET", "c" * 16)
    monkeypatch.setenv("CONTRACTUM_SOURCE_KEY_PASSPHRASE", "k" * 16)

    secrets = resolve_secrets(URL, Redactor())

    assert (secrets.password, secrets.token) == ("p" * 16, "t" * 16)
    assert (secrets.client_secret, secrets.key_passphrase) == ("c" * 16, "k" * 16)
    assert repr(secrets) == (
        "SecretValues(given=['password', 'token', 'client_secret', 'key_passphrase'])"
    )


@pytest.mark.usefixtures("keyring_on")
def test_the_keyring_fills_the_password_of_a_profile(os_keyring: MemoryKeyring) -> None:
    redactor = Redactor()

    secrets = resolve_secrets(PROFILE, redactor)

    assert secrets.password == CANARY
    assert os_keyring.reads == [("contractum-source", "prod-pg")]
    assert redactor.clean(CANARY) == "***"


@pytest.mark.usefixtures("keyring_on")
def test_the_keyring_user_of_a_url_names_kind_user_host_port_and_database() -> None:
    backend = MemoryKeyring(
        {("contractum-source", "postgres://alice@db.example:5432/shop"): CANARY}
    )
    assert resolve_secrets(URL, Redactor(), backend=backend).password == CANARY


@pytest.mark.usefixtures("keyring_on")
def test_the_environment_wins_and_the_keyring_is_not_read(
    monkeypatch: pytest.MonkeyPatch, os_keyring: MemoryKeyring
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_PROD_PG_PASSWORD", OTHER)
    assert resolve_secrets(PROFILE, Redactor()).password == OTHER
    assert os_keyring.reads == []


def test_keyring_off_reads_no_keyring(os_keyring: MemoryKeyring) -> None:
    assert resolve_secrets(PROFILE, Redactor()) == SecretValues()
    assert os_keyring.reads == []


@pytest.mark.usefixtures("keyring_on")
@pytest.mark.parametrize("error", [NoKeyringError("none"), KeyringError("locked")])
def test_a_keyring_error_means_no_secret(error: KeyringError) -> None:
    assert resolve_secrets(PROFILE, Redactor(), backend=BrokenKeyring(error)) == SecretValues()


@pytest.mark.usefixtures("keyring_on")
def test_a_fail_or_plaintext_backend_is_never_used() -> None:
    plaintext = type("PlaintextKeyring", (MemoryKeyring,), {"__module__": "keyrings.alt.file"})
    stored = {("contractum-source", "prod-pg"): CANARY}
    for backend in (fail.Keyring(), plaintext(stored)):
        assert resolve_secrets(PROFILE, Redactor(), backend=backend) == SecretValues()


@pytest.mark.usefixtures("keyring_on")
def test_nothing_found_reads_no_file(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, os_keyring: MemoryKeyring
) -> None:
    (tmp_path / ".pgpass").write_text(f"*:*:*:*:{CANARY}\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PGPASSWORD", CANARY)
    os_keyring.entries.clear()

    assert resolve_secrets(URL, Redactor()) == SecretValues()


@pytest.mark.parametrize(
    ("spec", "field"),
    [
        (SourceSpec("postgres"), "password"),
        (SourceSpec("sqlserver"), "password"),
        (SourceSpec("sqlserver", auth="entra-sp"), "client_secret"),
        (SourceSpec("sqlserver", auth="entra-default"), None),
        (SourceSpec("snowflake", auth="keypair"), "key_passphrase"),
        (SourceSpec("snowflake", auth="pat"), "token"),
        (SourceSpec("databricks", auth="pat"), "token"),
        (SourceSpec("databricks", auth="m2m"), "client_secret"),
        (SourceSpec("databricks"), None),
    ],
)
def test_the_keyring_entry_holds_the_secret_the_sign_in_needs(
    spec: SourceSpec, field: str | None
) -> None:
    assert keyring_field(spec) == field


@pytest.mark.usefixtures("keyring_on")
def test_a_sign_in_without_a_keyring_secret_reads_only_what_it_needs() -> None:
    spec = SourceSpec("databricks", host="adb.example", catalog="main", auth="pat")
    backend = MemoryKeyring({("contractum-source", "databricks://adb.example/main"): CANARY})
    assert resolve_secrets(spec, Redactor(), backend=backend).token == CANARY
    assert keyring_user(SourceSpec("snowflake", account="acme", database="DB")) == (
        "snowflake://acme/DB"
    )


def test_the_hint_names_only_the_variable_when_the_keyring_is_off() -> None:
    assert missing_secret_hint(PROFILE) == "set CONTRACTUM_SOURCE_PROD_PG_PASSWORD"


@pytest.mark.usefixtures("keyring_on")
def test_the_hint_names_the_keyring_entry_when_a_keyring_is_usable() -> None:
    assert missing_secret_hint(URL, backend=MemoryKeyring()) == (
        "set CONTRACTUM_SOURCE_PASSWORD or store it in the OS keyring "
        "(service contractum-source, user postgres://alice@db.example:5432/shop)"
    )
    assert missing_secret_hint(URL, backend=fail.Keyring()) == "set CONTRACTUM_SOURCE_PASSWORD"


# --- the PostgreSQL adapter -------------------------------------------------------------------


@pytest.fixture
def psycopg() -> Any:
    from support.drivers import require_driver

    return require_driver("psycopg")


def _connect_with(monkeypatch: pytest.MonkeyPatch, psycopg: Any, error: Exception) -> list[dict]:
    calls: list[dict[str, Any]] = []

    def refuse(**kwargs: Any) -> Any:
        calls.append(kwargs)
        raise error

    monkeypatch.setattr(psycopg, "connect", refuse)
    return calls


def test_a_refused_sign_in_is_a_source_error_naming_the_variable(
    monkeypatch: pytest.MonkeyPatch, psycopg: Any, assert_no_secret: Callable[..., None]
) -> None:
    from contractum.sources.live.postgres import NO_PASSFILE, PostgresSource

    monkeypatch.setenv("PGPASSWORD", OTHER)
    environment = dict(os.environ)
    error = psycopg.OperationalError(
        'connection failed: password authentication failed for user "alice"'
    )
    calls = _connect_with(monkeypatch, psycopg, error)

    source = PostgresSource(URL)
    with pytest.raises(SourceError) as raised:
        source.open()

    assert raised.value.code == "sign-in"
    assert "cannot sign in to PostgreSQL" in str(raised.value)
    assert raised.value.hint == "check the user name; set CONTRACTUM_SOURCE_PASSWORD"
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    # No secret given: an empty password, so libpq never falls back to PGPASSWORD.
    assert calls[0]["password"] == ""
    assert calls[0]["passfile"] == NO_PASSFILE
    assert_no_secret(repr(calls), OTHER)
    assert dict(os.environ) == environment


def test_a_driver_error_echoing_the_password_is_redacted(
    monkeypatch: pytest.MonkeyPatch, psycopg: Any, assert_no_secret: Callable[..., None]
) -> None:
    from contractum.sources.live.postgres import PostgresSource

    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", CANARY)
    calls = _connect_with(
        monkeypatch, psycopg, psycopg.OperationalError(f"bad conninfo password={CANARY} near")
    )

    source = PostgresSource(URL)
    with pytest.raises(SourceError) as raised:
        source.open()

    assert calls[0]["password"] == CANARY
    text = "".join(traceback.format_exception(raised.value)) + repr(raised.value)
    assert_no_secret(text, CANARY)
    assert raised.value.code == "sign-in"


def test_a_refused_connection_is_a_connect_error(
    monkeypatch: pytest.MonkeyPatch, psycopg: Any
) -> None:
    from contractum.sources.live.postgres import PostgresSource

    _connect_with(monkeypatch, psycopg, psycopg.OperationalError("Connection refused"))

    source = PostgresSource(URL)
    with pytest.raises(SourceError, match="cannot connect to PostgreSQL: OperationalError"):
        source.open()


def test_pgservice_is_refused_before_connecting(
    monkeypatch: pytest.MonkeyPatch, psycopg: Any
) -> None:
    from contractum.sources.live.postgres import PostgresSource

    monkeypatch.setenv("PGSERVICE", "prod")
    calls = _connect_with(monkeypatch, psycopg, AssertionError("connected"))

    with pytest.raises(ConfigError, match="PGSERVICE is set"):
        PostgresSource(URL)
    assert calls == []


def test_the_debug_traceback_passes_through_the_live_redactors(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    assert_no_secret: Callable[..., None],
) -> None:
    monkeypatch.setenv("CONTRACTUM_DEBUG", "1")
    redactor = Redactor()
    redactor.register(CANARY)
    try:
        raise RuntimeError(f"internal failure holding {CANARY}")
    except RuntimeError as exc:
        code = _report_internal_error(exc)

    err = capsys.readouterr().err
    assert code == 2
    assert "Traceback" in err
    assert "internal failure holding ***" in err
    assert_no_secret(err, CANARY)
    assert credentials.ENV_KEYRING == "CONTRACTUM_KEYRING"


def test_a_source_error_takes_only_a_known_code() -> None:
    assert SourceError("timeout", "slow").code == "timeout"
    with pytest.raises(ValueError, match="unknown source error code"):
        SourceError("boom", "x")


class _FailingCursor:
    """A cursor whose statements fail with ``error`` (None runs them and returns no row)."""

    connection = None

    def __init__(self, error: Exception | None) -> None:
        import psycopg as driver

        self.adapters = driver.adapters
        self.error = error

    def __enter__(self) -> _FailingCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> None:
        if self.error is not None:
            raise self.error

    def fetchall(self) -> list[Any]:
        return []


class _FailingConnection:
    connection = None
    read_only = False

    def __init__(self, error: Exception | None) -> None:
        import psycopg as driver

        self.adapters = driver.adapters
        self.error = error

    def cursor(self, name: str | None = None) -> _FailingCursor:
        return _FailingCursor(self.error)

    def close(self) -> None:
        return None


def _source_failing_with(
    monkeypatch: pytest.MonkeyPatch, psycopg: Any, error: Exception | None
) -> Any:
    from contractum.sources.live.postgres import PostgresSource

    monkeypatch.setattr(psycopg, "connect", lambda **kwargs: _FailingConnection(error))
    return PostgresSource(URL)


def test_a_cancelled_statement_is_a_timeout(monkeypatch: pytest.MonkeyPatch, psycopg: Any) -> None:
    source = _source_failing_with(monkeypatch, psycopg, psycopg.errors.QueryCanceled("cancel"))

    with pytest.raises(SourceError, match="stopped a statement after 600 seconds") as raised:
        source.resolve(["public.orders"])
    assert raised.value.code == "timeout"


def test_a_refused_read_is_a_refused_statement_and_fails_the_probe_structure(
    monkeypatch: pytest.MonkeyPatch, psycopg: Any
) -> None:
    denied = psycopg.errors.InsufficientPrivilege("permission denied for table orders")
    with _source_failing_with(monkeypatch, psycopg, denied) as source:
        with pytest.raises(SourceError, match="refused a catalog or sample read") as raised:
            source.resolve(["public.orders"])
        stages = source.probe().stages

    assert raised.value.code == "refused-statement"
    assert [(stage.name, stage.ok) for stage in stages] == [
        ("connect", True),
        ("sign-in", True),
        ("structure", False),
    ]


def test_an_error_of_the_sdk_passes_the_guard_unchanged(
    monkeypatch: pytest.MonkeyPatch, psycopg: Any
) -> None:
    from contractum.sources.live import gate

    source = _source_failing_with(monkeypatch, psycopg, None)
    refused = SourceError("refused-statement", "refused statement pg.resolve: Delete")

    def refuse(*args: Any) -> None:
        raise refused

    monkeypatch.setattr(gate, "execute_readonly", refuse)

    with pytest.raises(SourceError) as raised:
        source.resolve(["public.orders"])
    assert raised.value is refused
    assert source.probe().ok is False
