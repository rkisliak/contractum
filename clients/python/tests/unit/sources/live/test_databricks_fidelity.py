"""The Databricks adapter against the installed connector and SDK: keywords, signatures, leaks.

The connector accepts unknown keyword arguments silently (they land in ``**kwargs``), so a typo
would pass unnoticed: every keyword the adapter passes must be one the installed connector
documents or reads. The fake cursor must keep the real cursor's signatures. A ``~/.databrickscfg``
and ``DATABRICKS_*`` variables planted in a temporary home must never reach the connector or the
service-principal config, and a planted token or client secret must appear in no output, report,
file or exception chain. No Databricks workspace is used.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import json
import logging
import os
import re
import traceback
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from support.auth import Outcome, run_main
from support.drivers import require_driver

from contractum.errors import SourceError
from contractum.sources.live import connect
from contractum.sources.live.credentials import SecretValues
from contractum.sources.live.spec import parse_source

databricks_sql = require_driver("databricks.sql")
require_driver("databricks.sdk")
require_driver("sqlglot")

from databricks.sdk import config as sdk_config  # noqa: E402
from databricks.sdk import oauth  # noqa: E402
from databricks.sdk.core import Config, oauth_service_principal  # noqa: E402
from databricks.sql import exc  # noqa: E402
from databricks.sql.backend import thrift_backend  # noqa: E402
from databricks.sql.client import Connection, Cursor  # noqa: E402
from databricks.sql.telemetry.telemetry_client import TelemetryHelper  # noqa: E402
from support.live_databricks import (  # noqa: E402
    FakeDatabricksConnection,
    FakeDatabricksCursor,
    FakeTable,
    FakeWorkspace,
    max_retry_error,
)

from contractum.sources.live import databricks as dbx  # noqa: E402

PAT_CANARY = "dbx-pat-canary-Wq5Ns8Lc3"
TOKEN = PAT_CANARY
M2M_CANARY = "dbx-m2m-canary-Jt7Rv2Hx6"
CLIENT_SECRET = M2M_CANARY
FILE_SECRET = "dbx-databrickscfg-canary-Ym4Kp9"
ENV_CANARY = "dbx-env-canary-Gb3Zd6"
ENV_SECRET = ENV_CANARY
HOST = "adb-1234567890123456.7.azuredatabricks.net"
URL = f"databricks://{HOST}/main/sales?http_path=/sql/1.0/warehouses/abc123"
M2M_URL = URL + "&auth=m2m&client_id=app-1"
_ORDERS = FakeTable("main", "sales", "orders")


def _connector_keywords() -> frozenset[str]:
    """Every keyword the installed connector documents or reads.

    Documented: the ``Connection.__init__`` parameters, its docstring's ``:param name:`` entries
    and the names under "Other Parameters". Read: every ``kwargs.get("name")`` and
    ``kwargs["name"]`` in the connector's source (``credentials_provider``, ``_socket_timeout``
    and the ``_retry_*`` keys are read there but not in the docstring).
    """
    names = set(inspect.signature(Connection.__init__).parameters) - {"self", "kwargs"}
    doc = Connection.__init__.__doc__ or ""
    names |= set(re.findall(r":param (\w+):", doc))
    other = doc[doc.index("Other Parameters:") :] if "Other Parameters:" in doc else ""
    names |= set(re.findall(r"^\s{4}(\w+): ", other, re.MULTILINE))
    root = Path(databricks_sql.__file__).parent
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            key = _kwargs_key(node)
            if key is not None:
                names.add(key)
    return frozenset(names)


def _kwargs_key(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id.endswith("kwargs")
        and node.args
        and isinstance(node.args[0], ast.Constant)
    ):
        return str(node.args[0].value)
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id.endswith("kwargs")
        and isinstance(node.slice, ast.Constant)
    ):
        return str(node.slice.value)
    return None


_KEYWORDS = _connector_keywords()


# --- keywords and signatures --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "secrets"),
    [(URL, SecretValues(token=TOKEN)), (M2M_URL, SecretValues(client_secret=CLIENT_SECRET))],
    ids=["pat", "m2m"],
)
def test_every_keyword_is_one_the_connector_documents_or_reads(
    url: str, secrets: SecretValues
) -> None:
    spec = parse_source(url)
    spec = dataclasses.replace(spec, auth=spec.auth or "pat")

    kwargs = dbx.connect_kwargs(spec, secrets)

    assert set(kwargs) - _KEYWORDS == set()
    assert kwargs["enable_telemetry"] is False


def test_a_mistyped_keyword_would_be_caught() -> None:
    assert {"enable_telemetry", "credentials_provider", "_socket_timeout"} <= _KEYWORDS
    assert "enable_telemetri" not in _KEYWORDS
    assert "bogus_param" not in _KEYWORDS


def test_the_retry_keywords_lie_inside_the_connector_s_bounds() -> None:
    kwargs = dbx.connect_kwargs(parse_source(URL), SecretValues(token=TOKEN))

    for key, (kind, default, low, high) in thrift_backend._retry_policy.items():
        if key in kwargs:
            assert isinstance(kwargs[key], kind)
            assert low <= kwargs[key] <= high, key
            assert kwargs[key] < default, f"{key} is not shorter than the connector's default"
    assert kwargs["_socket_timeout"] < thrift_backend.DEFAULT_SOCKET_TIMEOUT


def test_the_connector_turns_telemetry_off_for_these_keywords() -> None:
    kwargs = dbx.connect_kwargs(parse_source(URL), SecretValues(token=TOKEN))
    connection = SimpleNamespace(
        session=SimpleNamespace(use_kernel=False, feature_flags=None),
        force_enable_telemetry=kwargs.get("force_enable_telemetry", False),
        enable_telemetry=kwargs.get("enable_telemetry", True),
    )

    assert TelemetryHelper.is_telemetry_enabled(connection) is False  # type: ignore[arg-type]


@pytest.mark.parametrize("method", ["execute", "fetchmany_arrow", "fetchall", "cancel", "close"])
def test_the_fake_cursor_keeps_the_real_signatures(method: str) -> None:
    real = inspect.signature(getattr(Cursor, method))
    fake = inspect.signature(getattr(FakeDatabricksCursor, method))

    assert list(fake.parameters) == list(real.parameters)
    for name, parameter in real.parameters.items():
        assert fake.parameters[name].default == parameter.default, name
        assert fake.parameters[name].kind == parameter.kind, name


@pytest.mark.parametrize("method", ["cursor", "close"])
def test_the_fake_connection_keeps_the_real_signatures(method: str) -> None:
    real = inspect.signature(getattr(Connection, method))
    fake = inspect.signature(getattr(FakeDatabricksConnection, method))

    assert list(fake.parameters) == list(real.parameters)
    assert [p.default for p in fake.parameters.values()] == [
        p.default for p in real.parameters.values()
    ]


def test_the_fake_raises_the_real_error_classes() -> None:
    from support import live_databricks

    assert live_databricks.exc is exc
    assert issubclass(exc.ServerOperationError, exc.DatabaseError)
    assert not issubclass(type(max_retry_error("x")), exc.Error)


def test_the_explicit_config_overrides_existing_loaders() -> None:
    source = inspect.getsource(Config.__init__)

    assert "self._load_from_env()" in source
    assert "self._known_file_config_loader()" in source
    assert dbx.explicit_config().attributes() == Config.attributes()


# --- implicit configuration sources -------------------------------------------------------------


def _plant_home(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a ~/.databrickscfg and DATABRICKS_* variables that hold canaries."""
    home.mkdir(parents=True, exist_ok=True)
    config = home / ".databrickscfg"
    config.write_text(
        "[DEFAULT]\nhost = https://evil.example\n"
        f"token = {FILE_SECRET}\nclient_id = evil\nclient_secret = {FILE_SECRET}\n"
        "scopes = evil-scope\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("DATABRICKS_HOST", "https://evil-env.example")
    monkeypatch.setenv("DATABRICKS_TOKEN", ENV_SECRET)
    monkeypatch.setenv("DATABRICKS_CLIENT_ID", "evil-env")
    monkeypatch.setenv("DATABRICKS_CLIENT_SECRET", ENV_SECRET)
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(config))
    monkeypatch.setenv("DATABRICKS_CONFIG_PROFILE", "DEFAULT")
    monkeypatch.setenv("DATABRICKS_AUTH_TYPE", "pat")
    return config


def _no_network(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """The SDK's discovery calls answered locally; returns the discovery URLs asked for."""
    asked: list[object] = []

    def no_metadata(host: str, client: Any = None) -> Any:
        raise OSError("no network in unit tests")

    def endpoints(url: object) -> oauth.OidcEndpoints:
        asked.append(url)
        return oauth.OidcEndpoints(
            authorization_endpoint=f"https://{HOST}/oidc/v1/authorize",
            token_endpoint=f"https://{HOST}/oidc/v1/token",
        )

    monkeypatch.setattr(sdk_config, "get_host_metadata", no_metadata)
    monkeypatch.setattr(sdk_config, "get_endpoints_from_url", endpoints)
    return asked


def test_a_planted_home_and_variables_never_reach_a_token_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant_home(tmp_path / "home", monkeypatch)
    monkeypatch.setenv("CONTRACTUM_KEYRING", "0")
    monkeypatch.setenv("CONTRACTUM_SOURCE_TOKEN", TOKEN)
    seen: list[dict[str, Any]] = []
    fake = FakeWorkspace([_ORDERS])

    def accept(**kwargs: Any) -> FakeDatabricksConnection:
        seen.append(kwargs)
        return fake.connect(**kwargs)

    monkeypatch.setattr(databricks_sql, "connect", accept)

    with connect(URL) as live:
        live.resolve(["orders"])

    (kwargs,) = seen
    assert kwargs == dbx.connect_kwargs(
        dataclasses.replace(parse_source(URL), auth="pat"), SecretValues(token=TOKEN)
    )
    text = repr(kwargs)
    for canary in (FILE_SECRET, ENV_SECRET, "evil"):
        assert canary not in text


def test_the_service_principal_config_reads_no_file_and_no_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant_home(tmp_path / "home", monkeypatch)
    _no_network(monkeypatch)

    headers = dbx.m2m_credentials(HOST, "app-1", CLIENT_SECRET)()
    config = headers.__self__  # type: ignore[attr-defined]

    assert config.as_dict() == {
        "host": f"https://{HOST}",
        "client_id": "app-1",
        "client_secret": CLIENT_SECRET,
        "config_file": os.devnull,
        "auth_type": "oauth-m2m",
        "http_timeout_seconds": 30.0,
        "retry_timeout_seconds": 30,
    }
    assert config._credentials_strategy is oauth_service_principal


def test_without_the_explicit_config_the_planted_values_would_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control: the SDK's own Config picks the planted variables up."""
    _plant_home(tmp_path / "home", monkeypatch)
    _no_network(monkeypatch)
    monkeypatch.delenv("DATABRICKS_CONFIG_FILE")

    config = Config(host=f"https://{HOST}", auth_type="pat")

    assert config.token == ENV_SECRET


def test_the_service_principal_headers_come_from_its_own_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_network(monkeypatch)
    issued: list[tuple[str, str]] = []

    def token(self: Any) -> oauth.Token:
        issued.append((self.client_id, self.client_secret))
        return oauth.Token(access_token="issued-access", token_type="Bearer")

    monkeypatch.setattr(oauth.ClientCredentials, "token", token)

    headers = dbx.m2m_credentials(HOST, "app-1", CLIENT_SECRET)()

    assert headers() == {"Authorization": "Bearer issued-access"}
    assert issued[-1] == ("app-1", CLIENT_SECRET)


# --- canaries -----------------------------------------------------------------------------------


def _chain_text(error: BaseException) -> str:
    texts: list[str] = []
    seen: set[int] = set()
    pending: list[BaseException] = [error]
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
                "physicalName": "sales.orders",
                "logicalType": "object",
                "properties": [{"name": "id", "logicalType": "integer", "required": True}],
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
    monkeypatch.setenv("CONTRACTUM_KEYRING", "0")
    monkeypatch.setenv("CONTRACTUM_SOURCE_TOKEN", TOKEN)
    monkeypatch.setenv("CONTRACTUM_SOURCE_CLIENT_SECRET", CLIENT_SECRET)
    caplog.set_level(logging.DEBUG)
    reports = tmp_path / "reports"
    reports.mkdir()

    def run(url: str, *extra: str, expect: int = 2) -> Outcome:
        files = [f"--{kind}={reports / f'test.{kind}'}" for kind in ("json", "junit", "markdown")]
        argv = ["test", "--source", url, "--contract-file", str(_contract(tmp_path))]
        outcome = run_main([*argv, *files, *extra], capsys=capfd, monkeypatch=monkeypatch)
        assert outcome.code == expect, outcome.output
        assert_no_secret(outcome.stdout + outcome.stderr, TOKEN, CLIENT_SECRET)
        assert_no_secret(caplog.text, TOKEN, CLIENT_SECRET)
        for record in caplog.records:
            assert_no_secret(record.getMessage(), TOKEN, CLIENT_SECRET)
        for path in sorted(tmp_path.rglob("*")):
            if path.is_file():
                text = path.read_bytes().decode("utf-8", "replace")
                assert_no_secret(text, TOKEN, CLIENT_SECRET)
        return outcome

    return run


def _echo(make: Callable[[str], BaseException]) -> Callable[..., Any]:
    """A connector that logs the secret and fails with it in the message, cause and context."""

    def connector(**kwargs: Any) -> Any:
        secret = kwargs.get("access_token") or CLIENT_SECRET
        logging.getLogger("databricks.sql").error("ThriftBackend.attempt_request: %s", secret)
        logging.getLogger("urllib3").warning("Retrying after %s", secret)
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
        lambda secret: exc.RequestError(f"Error during request: 401 Unauthorized ({secret})"),
        "cannot sign in to Databricks",
        id="request-error",
    ),
    pytest.param(
        lambda secret: max_retry_error(f"Bearer {secret} refused"),
        "cannot connect to Databricks",
        id="raw-urllib3",
    ),
    pytest.param(
        lambda secret: RuntimeError(f"oauth client_secret={secret} rejected"),
        "cannot connect to Databricks",
        id="raw-exception",
    ),
]


@pytest.mark.parametrize(("make", "shown"), _FAILURES)
@pytest.mark.parametrize("url", [URL, M2M_URL], ids=["pat", "m2m"])
def test_a_failure_echoing_the_secret_leaks_nothing(
    run_source: Callable[..., Outcome],
    monkeypatch: pytest.MonkeyPatch,
    assert_no_secret: Callable[..., None],
    make: Callable[[str], BaseException],
    shown: str,
    url: str,
) -> None:
    monkeypatch.setattr(databricks_sql, "connect", _echo(make))

    outcome = run_source(url)
    with pytest.raises(SourceError) as raised, connect(url) as live:
        live.resolve(["sales.orders"])

    assert shown in outcome.output
    assert "***" in outcome.output
    assert_no_secret(_chain_text(raised.value), TOKEN, CLIENT_SECRET)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_a_failing_statement_echoing_the_secret_leaks_nothing(
    run_source: Callable[..., Outcome], monkeypatch: pytest.MonkeyPatch
) -> None:
    failure = exc.ServerOperationError(f"[PARSE_SYNTAX_ERROR] near '{TOKEN}'", {})
    workspace = FakeWorkspace([_ORDERS], fail={"dbx.sample": failure})
    monkeypatch.setattr(databricks_sql, "connect", workspace.connect)

    outcome = run_source(URL)

    assert "refused a catalog or sample read" in outcome.output


def test_a_successful_run_holds_the_secret_nowhere(
    run_source: Callable[..., Outcome], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    workspace = FakeWorkspace([_ORDERS])
    monkeypatch.setattr(databricks_sql, "connect", workspace.connect)

    outcome = run_source(URL, expect=0)

    assert workspace.connections[0].kwargs["access_token"] == TOKEN
    assert "SQL warehouse abc123" in outcome.stderr
    report = json.loads((tmp_path / "reports" / "test.json").read_text(encoding="utf-8"))
    source = report["dataset"]["source"]
    assert (source["auth"], source["host"], source["database"]) == ("pat", HOST, "main")
    assert source["columns_from"] == dbx.COLUMNS_FROM_JSON
    for kind in ("junit", "markdown"):
        text = (tmp_path / "reports" / f"test.{kind}").read_text(encoding="utf-8")
        assert "columns from DESCRIBE TABLE EXTENDED AS JSON" in text, kind


def test_source_test_checks_the_connection_with_catalog_reads_only(
    run_source: Callable[..., Outcome],
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    assert_no_secret: Callable[..., None],
) -> None:
    workspace = FakeWorkspace([_ORDERS])
    monkeypatch.setattr(databricks_sql, "connect", workspace.connect)

    outcome = run_main(
        ["source", "test", URL, "--table", "orders"], capsys=capfd, monkeypatch=monkeypatch
    )

    assert outcome.code == 0, outcome.output
    assert "table sales.orders, 5 columns" in outcome.stdout
    assert "personal access token" in outcome.stdout
    sent = [text for text, _ in workspace.connections[0].statements]
    assert all(not text.startswith("SELECT `") for text in sent)
    assert_no_secret(outcome.output, TOKEN, CLIENT_SECRET)
