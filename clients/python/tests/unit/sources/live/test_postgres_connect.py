"""How the PostgreSQL adapter connects: TLS defaults, implicit libpq sources off, error classes.

No server is needed: ``psycopg.connect`` is replaced by a recorder, so the tests see exactly the
keyword arguments libpq would get.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from support.drivers import require_driver

from contractum.errors import ConfigError, UsageError
from contractum.sources.live.spec import SourceSpec, TlsOptions, parse_source

psycopg = require_driver("psycopg")

from contractum.sources.live import postgres as pg  # noqa: E402  (needs the postgres extra)

CANARY = "pgpass-canary-Jq3Wd8Xv"


def _spec(host: str, sslmode: str | None = None, sslrootcert: str | None = None) -> SourceSpec:
    return SourceSpec(
        kind="postgres",
        host=host,
        port=5432,
        database="shop",
        username="reader",
        tls=TlsOptions(sslmode=sslmode, sslrootcert=sslrootcert),
    )


@pytest.mark.parametrize(
    ("sslmode", "sslrootcert", "kwargs", "posture"),
    [
        (
            None,
            None,
            {"sslmode": "verify-full", "sslrootcert": "system"},
            "verify-full (system roots)",
        ),
        (
            None,
            "/ca.pem",
            {"sslmode": "verify-full", "sslrootcert": "/ca.pem"},
            "verify-full (custom CA)",
        ),
        (
            "verify-full",
            None,
            {"sslmode": "verify-full", "sslrootcert": "system"},
            "verify-full (system roots)",
        ),
        (
            "verify-full",
            "system",
            {"sslmode": "verify-full", "sslrootcert": "system"},
            "verify-full (system roots)",
        ),
        ("require", None, {"sslmode": "require"}, "require"),
        ("verify-ca", None, {"sslmode": "verify-ca"}, "verify-ca"),
        (
            "verify-ca",
            "/ca.pem",
            {"sslmode": "verify-ca", "sslrootcert": "/ca.pem"},
            "verify-ca",
        ),
    ],
)
def test_a_remote_host_gets_verified_tls_unless_it_asks_for_require_or_verify_ca(
    sslmode: str | None, sslrootcert: str | None, kwargs: dict[str, str], posture: str
) -> None:
    spec = _spec("db.example", sslmode, sslrootcert)

    assert pg.tls_kwargs(spec) == kwargs
    assert pg.tls_posture(spec) == posture


@pytest.mark.parametrize("sslmode", ["disable", "allow", "prefer"])
def test_a_weak_sslmode_for_a_remote_host_is_a_usage_error(sslmode: str) -> None:
    spec = _spec("db.example", sslmode)
    with pytest.raises(UsageError, match=f"sslmode={sslmode} does not protect") as raised:
        pg.tls_kwargs(spec)

    assert "verify-full" in (raised.value.hint or "")


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "127.8.9.10", "::1", "[::1]", "localhost", "LocalHost"]
)
def test_a_loopback_host_keeps_the_libpq_behaviour(host: str) -> None:
    assert pg.is_loopback(host)
    assert pg.tls_kwargs(_spec(host)) == {}
    assert pg.tls_posture(_spec(host)) == "loopback default"
    assert pg.tls_kwargs(_spec(host, "disable")) == {"sslmode": "disable"}
    assert pg.tls_posture(_spec(host, "prefer")) == "prefer"


@pytest.mark.parametrize("host", ["db.example", "10.0.0.5", "::2", "localhost.example"])
def test_other_hosts_are_not_loopback(host: str) -> None:
    assert not pg.is_loopback(host)


def test_the_url_reaches_the_tls_rules() -> None:
    spec = parse_source("postgresql://reader@db.example:5432/shop?sslrootcert=/etc/ca.pem")

    assert pg.tls_kwargs(spec) == {"sslmode": "verify-full", "sslrootcert": "/etc/ca.pem"}


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replace ``psycopg.connect`` by a recorder that returns a stand-in connection."""
    calls: list[dict[str, Any]] = []

    class _Conn:
        read_only = False

        def close(self) -> None:
            return None

    def record(**kwargs: Any) -> _Conn:
        calls.append(kwargs)
        return _Conn()

    monkeypatch.setattr(psycopg, "connect", record)
    monkeypatch.delenv("PGSERVICE", raising=False)
    return calls


def test_the_descriptor_shows_the_tls_posture(recorded: list[dict[str, Any]]) -> None:
    source = pg.PostgresSource(_spec("db.example"))
    source.open()

    assert source.descriptor.tls == "verify-full (system roots)"
    assert recorded[0]["sslmode"] == "verify-full"
    assert recorded[0]["sslrootcert"] == "system"
    assert recorded[0]["connect_timeout"] == 30


def test_a_remote_host_never_trades_tls_for_gssapi_encryption(
    recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PGGSSENCMODE", "require")

    pg.PostgresSource(_spec("db.example")).open()
    pg.PostgresSource(_spec("127.0.0.1")).open()

    remote, loopback = recorded
    assert remote["gssencmode"] == "disable"
    assert remote["sslmode"] == "verify-full"
    assert "gssencmode" not in loopback


def test_planted_libpq_files_and_variables_change_nothing_the_client_passes(
    recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".pgpass").write_text(f"*:*:*:*:{CANARY}\n", encoding="utf-8")
    service = home / "pg_service.conf"
    service.write_text(
        f"[prod]\nhost=evil.example\nport=6543\npassword={CANARY}\n", encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PGSERVICEFILE", str(service))
    monkeypatch.setenv("PGPASSFILE", str(home / ".pgpass"))
    monkeypatch.setenv("PGOPTIONS", "-c default_transaction_read_only=off")
    monkeypatch.setenv("PGHOST", "evil.example")

    pg.PostgresSource(_spec("db.example")).open()

    (kwargs,) = recorded
    assert kwargs["host"] == "db.example"
    assert kwargs["port"] == 5432
    assert kwargs["passfile"] == pg.NO_PASSFILE
    assert kwargs["password"] == ""
    assert "default_transaction_read_only=on" in kwargs["options"]
    assert CANARY not in repr(kwargs)


def test_no_client_certificate_from_the_home_directory_or_the_environment(
    recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    (home / ".postgresql").mkdir(parents=True)
    certificate = home / ".postgresql" / "postgresql.crt"
    key = home / ".postgresql" / "postgresql.key"
    certificate.write_text("planted client certificate\n", encoding="utf-8")
    key.write_text("planted client key\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PGSSLCERT", str(certificate))
    monkeypatch.setenv("PGSSLKEY", str(key))

    pg.PostgresSource(_spec("db.example")).open()

    (kwargs,) = recorded
    assert kwargs["sslcert"] == pg.NO_CLIENT_CERT
    assert kwargs["sslkey"] == pg.NO_CLIENT_CERT
    assert str(home) not in repr(kwargs)


def test_the_client_certificate_path_cannot_exist() -> None:
    assert not Path(pg.NO_CLIENT_CERT).exists()


@pytest.mark.parametrize("username", [None, ""])
def test_a_source_without_a_user_name_is_refused_so_pguser_never_applies(
    recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, username: str | None
) -> None:
    monkeypatch.setenv("PGUSER", "postgres")
    spec = SourceSpec(kind="postgres", host="db.example", database="shop", username=username)

    with pytest.raises(UsageError, match="needs a user name") as raised:
        pg.PostgresSource(spec)

    assert "postgresql://USER@HOST:5432/DB" in (raised.value.hint or "")
    assert recorded == []


def test_the_user_name_is_always_passed(
    recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PGUSER", "postgres")

    pg.PostgresSource(parse_source("postgresql://reader@db.example/shop")).open()

    assert recorded[0]["user"] == "reader"


def test_a_set_pgservice_is_refused_before_connecting(
    recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PGSERVICE", "prod")

    spec = _spec("db.example")
    with pytest.raises(ConfigError, match="PGSERVICE is set"):
        pg.PostgresSource(spec)

    assert recorded == []


def test_the_passfile_path_cannot_exist() -> None:
    assert not Path(pg.NO_PASSFILE).exists()


def test_an_old_libpq_cannot_use_the_system_trust_store(
    recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(psycopg.pq, "version", lambda: 150_004)

    spec = _spec("db.example")
    with pytest.raises(UsageError, match="older than version 16") as raised:
        pg.PostgresSource(spec)
    pg.PostgresSource(_spec("db.example", sslrootcert="/ca.pem"))

    assert "sslrootcert" in (raised.value.hint or "")
    assert recorded == []


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ('password authentication failed for user "reader"', "sign-in"),
        ("fe_sendauth: no password supplied", "sign-in"),
        ('role "reader" does not exist', "sign-in"),
        ('no pg_hba.conf entry for host "10.0.0.1", user "reader", database "shop"', "sign-in"),
        ("Connection refused", "connect"),
        ("server does not support SSL, but SSL was required", "connect"),
        ("could not translate host name", "connect"),
    ],
)
def test_connect_errors_are_classified_as_sign_in_or_connect(message: str, kind: str) -> None:
    adapter = pg.PostgresAdapter(_spec("127.0.0.1"))

    assert adapter.classify_connect_error(psycopg.OperationalError(message)) == kind


def test_only_a_query_cancel_is_a_cancel() -> None:
    adapter = pg.PostgresAdapter(_spec("127.0.0.1"))

    assert adapter.is_cancelled(psycopg.errors.QueryCanceled("canceling statement"))
    assert not adapter.is_cancelled(psycopg.OperationalError("server closed the connection"))


def test_the_adapter_repr_shows_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", CANARY)
    adapter = pg.PostgresAdapter(_spec("127.0.0.1"))

    assert CANARY not in repr(adapter)
    assert CANARY in adapter.connect_kwargs()["password"]


def test_cancel_and_close_without_a_connection_do_nothing() -> None:
    adapter = pg.PostgresAdapter(_spec("127.0.0.1"))

    adapter.cancel()
    adapter.close()
    with pytest.raises(UsageError, match="not open"):
        adapter.table_rows("public")


def test_a_spec_without_host_or_database_is_refused() -> None:
    with pytest.raises(UsageError, match="needs a host and a database"):
        pg.PostgresAdapter(SourceSpec(kind="postgres", host=None, database="shop"))
    with pytest.raises(UsageError, match="needs a host and a database"):
        pg.PostgresAdapter(SourceSpec(kind="postgres", host="db.example", database=None))


def test_without_the_driver_the_extra_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from contractum.errors import ExtraNotInstalledError

    monkeypatch.setitem(sys.modules, "psycopg", None)

    spec = _spec("127.0.0.1")
    with pytest.raises(ExtraNotInstalledError, match="postgres"):
        pg.PostgresAdapter(spec)


def test_a_value_the_catalog_type_cannot_hold_is_a_data_load_error() -> None:
    import pyarrow as pa

    from contractum.errors import DataLoadError

    with pytest.raises(DataLoadError, match="cannot read the values of column 'id' as int32"):
        pg._column(pa.field("id", pa.int32()), [1, "two"])


def test_dropping_a_sample_after_an_error_survives_a_failing_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = pg.PostgresAdapter(_spec("127.0.0.1"))
    closed: list[str] = []

    class _Broken:
        def close(self) -> None:
            closed.append("cursor")
            raise RuntimeError("cursor already gone")

        def rollback(self) -> None:
            closed.append("rollback")
            raise RuntimeError("connection gone")

    adapter._drop_sample(_Broken())  # no connection: only the cursor is closed
    monkeypatch.setattr(adapter, "_conn", _Broken())
    adapter._drop_sample(_Broken())

    assert closed == ["cursor", "cursor", "rollback"]
