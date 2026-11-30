"""Saved source profiles: ``[sources.NAME]`` tables hold non-secret keys only."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from contractum.errors import ConfigError
from contractum.sources.live.profiles import (
    SOURCE_PROFILE_KEYS,
    SourceProfile,
    load_source_profiles,
)


@pytest.fixture
def file(tmp_path: Path) -> Path:
    return tmp_path / "profiles.toml"


def _write(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def test_the_profile_keys_are_the_non_secret_settings() -> None:
    assert SOURCE_PROFILE_KEYS == (
        "kind",
        "host",
        "port",
        "database",
        "catalog",
        "schema",
        "warehouse",
        "http_path",
        "account",
        "username",
        "auth",
        "role",
        "private_key_file",
        "tenant_id",
        "client_id",
        "sslmode",
        "sslrootcert",
        "trust_server_certificate",
    )


def test_source_tables_load_next_to_server_profiles(file: Path) -> None:
    _write(
        file,
        '[profiles.work]\nurl = "https://contractum.example"\n\n'
        '[sources.prod-pg]\nkind = "postgres"\nhost = "db.example"\nport = 6543\n'
        'database = "shop"\nsslmode = "verify-full"\n\n'
        '[sources.azure]\nkind = "sqlserver"\nhost = "sql.example"\ndatabase = "db"\n'
        'tenant_id = "t-1"\nclient_id = "c-1"\ntrust_server_certificate = false\n\n'
        '[sources.wh]\nkind = "snowflake"\naccount = "acme"\ndatabase = "SALES"\n'
        'private_key_file = "/keys/rsa_key.p8"\n',
    )

    assert load_source_profiles(file) == {
        "prod-pg": SourceProfile(
            kind="postgres", host="db.example", port=6543, database="shop", sslmode="verify-full"
        ),
        "azure": SourceProfile(
            kind="sqlserver",
            host="sql.example",
            database="db",
            tenant_id="t-1",
            client_id="c-1",
            trust_server_certificate=False,
        ),
        "wh": SourceProfile(
            kind="snowflake", account="acme", database="SALES", private_key_file="/keys/rsa_key.p8"
        ),
    }


def test_no_file_or_no_sources_table_means_no_profiles(file: Path) -> None:
    assert load_source_profiles(file) == {}
    _write(file, '[profiles.work]\nurl = "https://contractum.example"\n')
    assert load_source_profiles(file) == {}


def test_the_default_path_is_the_profiles_file(tmp_path: Path) -> None:
    _write(tmp_path / "config", '[sources.x]\nkind = "postgres"\n')
    assert load_source_profiles() == {"x": SourceProfile(kind="postgres")}


@pytest.mark.parametrize(
    ("key", "variable"),
    [
        ("password", "CONTRACTUM_SOURCE_PROD_PG_PASSWORD"),
        ("token", "CONTRACTUM_SOURCE_PROD_PG_TOKEN"),
        ("client_secret", "CONTRACTUM_SOURCE_PROD_PG_CLIENT_SECRET"),
        ("private_key_passphrase", "CONTRACTUM_SOURCE_PROD_PG_KEY_PASSPHRASE"),
        ("private_key", "CONTRACTUM_SOURCE_PROD_PG_TOKEN"),
    ],
)
def test_a_secret_looking_key_is_refused_without_its_value(
    file: Path,
    key: str,
    variable: str,
    canary_token: str,
    assert_no_secret: Callable[..., None],
) -> None:
    _write(file, f'[sources.prod-pg]\nkind = "postgres"\n{key} = "{canary_token}"\n')

    with pytest.raises(ConfigError, match="looks like a secret") as raised:
        load_source_profiles(file)

    assert variable in (raised.value.hint or "")
    assert "OS keyring (service contractum-source, user prod-pg)" in (raised.value.hint or "")
    assert_no_secret(str(raised.value) + (raised.value.hint or ""), canary_token)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('[sources.x]\nkind = "postgres"\ncolour = "red"\n', "unknown key 'colour'"),
        ('[sources.x]\nhost = "db.example"\n', "needs a kind"),
        ('[sources.x]\nkind = "mysql"\n', "needs a kind"),
        ('[sources.x]\nkind = "postgres"\nport = "5432"\n', "must be a number"),
        ('[sources.x]\nkind = "postgres"\nport = true\n', "must be a number"),
        (
            '[sources.x]\nkind = "sqlserver"\ntrust_server_certificate = "yes"\n',
            "must be true or false",
        ),
        ('[sources.x]\nkind = "postgres"\nhost = ""\n', "non-empty string"),
        ('[sources.x]\nkind = "postgres"\nhost = 5\n', "non-empty string"),
        ('[sources.x]\nkind = "postgres"\nhost = "db\\u0000x"\n', "control or formatting"),
        ('[sources."bad name"]\nkind = "postgres"\n', "source profile name"),
        ("[sources]\nx = 1\n", "must be a table"),
        ('sources = "no"\n', "table of source tables"),
    ],
)
def test_a_bad_source_table_is_a_config_error(file: Path, body: str, message: str) -> None:
    _write(file, body)
    with pytest.raises(ConfigError, match=message):
        load_source_profiles(file)
