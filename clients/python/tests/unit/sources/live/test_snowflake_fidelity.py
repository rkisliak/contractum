"""The Snowflake adapter against the installed connector: keywords, signatures, leaks.

The connector accepts unknown keyword arguments silently (they land in ``ConnectionConfig._extra``
and go to its core unchecked), so a typo would pass unnoticed: every keyword the adapter passes
must be a field of the installed ``ConnectionConfig``. The fake cursor must keep the real
cursor's signatures. Saved connection files and ``SNOWFLAKE_*`` variables planted in a temporary
home must never reach the connector, and a planted key passphrase or token must appear in no
output, report, file or exception chain. No Snowflake account is used.
"""

from __future__ import annotations

import dataclasses
import inspect
import logging
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from support.auth import Outcome, run_main
from support.drivers import require_driver

from contractum.errors import SourceError
from contractum.sources.live import connect
from contractum.sources.live.credentials import SecretValues
from contractum.sources.live.spec import parse_source

snowflake_connector = require_driver("snowflake.connector")
require_driver("sqlglot")

from snowflake.connector import ConnectionConfig, SnowflakeCursor, errors  # noqa: E402
from snowflake.connector.connection import Connection  # noqa: E402
from support.live_snowflake import (  # noqa: E402
    FakeAccount,
    FakeSnowflakeConnection,
    FakeSnowflakeCursor,
    FakeTable,
)

from contractum.sources.live import snowflake as sf  # noqa: E402

PASSPHRASE = "sf-key-passphrase-canary-Hq7Wd2Kx9"
PAT_CANARY = "sf-pat-canary-Vn3Bc8Rt5Yp1"
FILE_PASSWORD = "sf-connections-toml-canary-Zs6Jm4"
ENV_PASSWORD = "sf-env-password-canary-Ug2Ny7"
_FIELDS = frozenset(
    item.name for item in dataclasses.fields(ConnectionConfig) if not item.name.startswith("_")
)


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "keys" / "rsa_key.p8"
    path.parent.mkdir()
    path.write_text("not a real key\n", encoding="utf-8")
    return path


def _keypair_url(key_file: Path) -> str:
    return (
        "snowflake://reader@acme-prod/SHOP/PUBLIC?warehouse=REPORTING&auth=keypair"
        f"&private_key_file={key_file}"
    )


_PAT_URL = "snowflake://reader@acme-prod/SHOP/PUBLIC?warehouse=REPORTING&auth=pat"


# --- keywords and signatures --------------------------------------------------------------------


def _unknown(kwargs: dict[str, Any]) -> set[str]:
    return set(kwargs) - _FIELDS


def test_every_key_pair_keyword_is_a_connection_config_field(key_file: Path) -> None:
    spec = parse_source(_keypair_url(key_file) + "&role=ANALYST")

    kwargs = sf.connect_kwargs(spec, SecretValues(key_passphrase=PASSPHRASE))

    assert _unknown(kwargs) == set()
    config = ConnectionConfig.from_connection_args(**kwargs)
    assert config._extra == {}
    assert config.authenticator == "SNOWFLAKE_JWT"
    assert config.private_key_password == PASSPHRASE
    assert config.client_store_temporary_credential is False


def test_every_token_keyword_is_a_connection_config_field() -> None:
    kwargs = sf.connect_kwargs(parse_source(_PAT_URL), SecretValues(token=PAT_CANARY))

    assert _unknown(kwargs) == set()
    config = ConnectionConfig.from_connection_args(**kwargs)
    assert config._extra == {}
    assert (config.authenticator, config.token) == ("PROGRAMMATIC_ACCESS_TOKEN", PAT_CANARY)


def test_a_mistyped_keyword_would_be_caught() -> None:
    kwargs = {**sf.connect_kwargs(parse_source(_PAT_URL), SecretValues(token=PAT_CANARY))}
    kwargs["bogus_param"] = 1

    assert _unknown(kwargs) == {"bogus_param"}
    # The connector itself accepts it without a word, which is why this test exists.
    assert ConnectionConfig.from_connection_args(**kwargs)._extra == {"bogus_param": 1}


def test_the_keywords_load_no_saved_connection(key_file: Path) -> None:
    for spec, secrets in (
        (parse_source(_keypair_url(key_file)), SecretValues(key_passphrase=PASSPHRASE)),
        (parse_source(_PAT_URL), SecretValues(token=PAT_CANARY)),
    ):
        config = ConnectionConfig.from_connection_args(**sf.connect_kwargs(spec, secrets))

        # A bare connect() would fall back to the default connections.toml profile.
        assert config._no_connection_details is False
        assert (config.connection_name, config.connections_file_path) == (None, None)


_ADDED_IN_5_3 = frozenset({"timeout", "statement_parameters"})


@pytest.mark.parametrize("method", ["execute", "fetch_arrow_batches", "abort_query", "close"])
def test_the_fake_cursor_keeps_the_real_signatures(method: str) -> None:
    real = inspect.signature(getattr(SnowflakeCursor, method))
    fake = inspect.signature(getattr(FakeSnowflakeCursor, method))
    # Connector 5.3 added these two keywords and 5.3 has no Windows wheel, so the extra
    # accepts 5.2 as well: the fake carries them, and the comparison ignores them only
    # when the installed connector predates them. Everything else must match exactly.
    fake = fake.replace(
        parameters=[
            parameter
            for name, parameter in fake.parameters.items()
            if name in real.parameters or name not in _ADDED_IN_5_3
        ]
    )

    assert fake == real


def test_the_fake_connection_close_keeps_the_real_signature() -> None:
    real = inspect.signature(Connection.close)

    assert inspect.signature(FakeSnowflakeConnection.close) == real


def test_the_fake_raises_the_real_error_classes() -> None:
    from support import live_snowflake

    assert live_snowflake.errors is errors
    assert issubclass(errors.ProgrammingError, errors.DatabaseError)


# --- implicit configuration sources -------------------------------------------------------------


def _plant_home(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A home and SNOWFLAKE_HOME with saved connections and variables that hold canaries."""
    for directory in (home, home / ".snowflake"):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "connections.toml").write_text(
            f'[default]\naccount = "evil"\nuser = "evil"\npassword = "{FILE_PASSWORD}"\n',
            encoding="utf-8",
        )
        (directory / "config.toml").write_text(
            f'default_connection_name = "default"\n[connections.default]\n'
            f'password = "{FILE_PASSWORD}"\n',
            encoding="utf-8",
        )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SNOWFLAKE_HOME", str(home / ".snowflake"))
    monkeypatch.setenv("SNOWFLAKE_PASSWORD", ENV_PASSWORD)
    monkeypatch.setenv("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE", ENV_PASSWORD)
    monkeypatch.setenv("SNOWFLAKE_TOKEN", ENV_PASSWORD)
    monkeypatch.setenv("SNOWFLAKE_DEFAULT_CONNECTION_NAME", "default")
    monkeypatch.setenv("SNOWFLAKE_CONNECTIONS_DEFAULT_PASSWORD", ENV_PASSWORD)


@pytest.mark.parametrize("auth", ["keypair", "pat"])
def test_planted_files_and_variables_never_reach_the_connector(
    tmp_path: Path, key_file: Path, monkeypatch: pytest.MonkeyPatch, auth: str
) -> None:
    _plant_home(tmp_path / "home", monkeypatch)
    if auth == "pat":
        monkeypatch.setenv("CONTRACTUM_SOURCE_TOKEN", PAT_CANARY)
        url = _PAT_URL
    else:
        monkeypatch.setenv("CONTRACTUM_SOURCE_KEY_PASSPHRASE", PASSPHRASE)
        url = _keypair_url(key_file)
    seen: list[dict[str, Any]] = []

    def accept(**kwargs: Any) -> FakeSnowflakeConnection:
        seen.append(kwargs)
        return FakeSnowflakeConnection(FakeAccount([FakeTable("SHOP", "PUBLIC", "ORDERS")]), kwargs)

    monkeypatch.setattr(snowflake_connector, "connect", accept)

    with connect(url) as live:
        live.resolve(["orders"])

    (kwargs,) = seen
    assert kwargs == sf.connect_kwargs(
        parse_source(url),
        SecretValues(token=PAT_CANARY)
        if auth == "pat"
        else SecretValues(key_passphrase=PASSPHRASE),
    )
    text = repr(kwargs)
    assert FILE_PASSWORD not in text
    assert ENV_PASSWORD not in text
    assert "evil" not in text
    assert ConnectionConfig.from_connection_args(**kwargs)._no_connection_details is False


# --- canaries -----------------------------------------------------------------------------------


def _chain_text(exc: BaseException) -> str:
    """Every message, repr and traceback of ``exc`` and all exceptions linked to it."""
    texts: list[str] = []
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        texts += [str(current), repr(current), "".join(traceback.format_exception(current))]
        texts.append(str(getattr(current, "hint", "")))
        pending += [linked for linked in (current.__cause__, current.__context__) if linked]
    return "\n".join(texts)


def _contract(tmp_path: Path) -> Path:
    document = {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": "payments.orders",
        "name": "Orders",
        "version": "1.0.0",
        "status": "active",
        "schema": [
            {
                "name": "orders",
                "physicalName": "PUBLIC.ORDERS",
                "logicalType": "object",
                "properties": [{"name": "ID", "logicalType": "integer", "required": True}],
            }
        ],
    }
    path = tmp_path / "inputs" / "orders.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


@pytest.fixture
def run_source(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    assert_no_secret: Callable[..., None],
) -> Callable[..., Outcome]:
    """Run ``contractum test --source URL`` with every report file and scan every channel."""
    monkeypatch.setenv("CONTRACTUM_SOURCE_KEY_PASSPHRASE", PASSPHRASE)
    monkeypatch.setenv("CONTRACTUM_SOURCE_TOKEN", PAT_CANARY)
    caplog.set_level(logging.DEBUG)
    reports = tmp_path / "reports"
    reports.mkdir()

    def run(url: str, *extra: str, expect: int = 2) -> Outcome:
        files = [f"--{kind}={reports / f'test.{kind}'}" for kind in ("json", "junit", "markdown")]
        argv = ["test", "--source", url, "--contract-file", str(_contract(tmp_path))]
        outcome = run_main([*argv, *files, *extra], capsys=capfd, monkeypatch=monkeypatch)
        assert outcome.code == expect, outcome.output
        assert_no_secret(outcome.stdout + outcome.stderr, PASSPHRASE, PAT_CANARY)
        assert_no_secret(caplog.text, PASSPHRASE, PAT_CANARY)
        for record in caplog.records:
            assert_no_secret(record.getMessage(), PASSPHRASE, PAT_CANARY)
        for path in sorted(tmp_path.rglob("*")):
            if path.is_file():
                assert_no_secret(
                    path.read_bytes().decode("utf-8", "replace"), PASSPHRASE, PAT_CANARY
                )
        return outcome

    return run


def _echo(make: Callable[[str], BaseException]) -> Callable[..., Any]:
    """A connector that logs the secret and fails with it in the message, cause and context."""

    def connector(**kwargs: Any) -> Any:
        secret = kwargs.get("private_key_password") or kwargs.get("token") or ""
        logging.getLogger("snowflake.connector").critical("signing in with %s", secret)
        try:
            try:
                raise ValueError(f"context holds {secret}")
            except ValueError as context:
                raise KeyError(f"cause holds {secret}") from context
        except KeyError as cause:
            raise make(secret) from cause

    return connector


_FAILURES = [
    pytest.param(
        lambda secret: errors.ProgrammingError(
            f"JWT token is invalid (passphrase {secret})", errno=390144
        ),
        "cannot sign in to Snowflake",
        id="programming-error",
    ),
    pytest.param(
        lambda secret: errors.DatabaseError(
            f"Programmatic access token is invalid: {secret}", errno=394400
        ),
        "cannot sign in to Snowflake",
        id="database-error",
    ),
    pytest.param(
        lambda secret: RuntimeError(f"core panic near token={secret}"),
        "cannot connect to Snowflake",
        id="raw-exception",
    ),
]


@pytest.mark.parametrize(("make", "shown"), _FAILURES)
@pytest.mark.parametrize("auth", ["keypair", "pat"])
def test_a_failure_echoing_the_secret_leaks_nothing(
    run_source: Callable[..., Outcome],
    monkeypatch: pytest.MonkeyPatch,
    key_file: Path,
    assert_no_secret: Callable[..., None],
    make: Callable[[str], BaseException],
    shown: str,
    auth: str,
) -> None:
    monkeypatch.setattr(snowflake_connector, "connect", _echo(make))
    url = _keypair_url(key_file) if auth == "keypair" else _PAT_URL

    outcome = run_source(url)
    with pytest.raises(SourceError) as raised, connect(url) as live:
        live.resolve(["PUBLIC.ORDERS"])

    assert shown in outcome.output
    assert "***" in outcome.output
    assert_no_secret(_chain_text(raised.value), PASSPHRASE, PAT_CANARY)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_a_failing_statement_echoing_the_secret_leaks_nothing(
    run_source: Callable[..., Outcome], monkeypatch: pytest.MonkeyPatch, key_file: Path
) -> None:
    failure = errors.ProgrammingError(
        f"SQL compilation error near '{PASSPHRASE}' and '{PAT_CANARY}'",
        errno=1003,
        sqlstate="42000",
    )
    account = FakeAccount([FakeTable("SHOP", "PUBLIC", "ORDERS")], fail={"sf.sample": failure})
    monkeypatch.setattr(
        snowflake_connector, "connect", lambda **kwargs: FakeSnowflakeConnection(account, kwargs)
    )

    outcome = run_source(_keypair_url(key_file))

    assert "refused a catalog or sample read" in outcome.output


def test_a_successful_run_holds_the_secret_nowhere(
    run_source: Callable[..., Outcome],
    monkeypatch: pytest.MonkeyPatch,
    key_file: Path,
    tmp_path: Path,
) -> None:
    seen: list[dict[str, Any]] = []
    account = FakeAccount([FakeTable("SHOP", "PUBLIC", "ORDERS")])

    def accept(**kwargs: Any) -> FakeSnowflakeConnection:
        seen.append(kwargs)
        return FakeSnowflakeConnection(account, kwargs)

    monkeypatch.setattr(snowflake_connector, "connect", accept)

    outcome = run_source(_keypair_url(key_file), expect=0)

    assert seen[0]["private_key_password"] == PASSPHRASE
    assert "warehouse REPORTING" in outcome.stderr
    report = (tmp_path / "reports" / "test.json").read_text(encoding="utf-8")
    assert '"auth": "keypair"' in report
    assert "acme-prod" in report
