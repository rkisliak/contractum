"""``parse_source`` and ``split_name``: source parts, the refusals that keep secrets out of URLs
and profiles, and the strict table-name rules."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from contractum.errors import UsageError
from contractum.sources.live import SourceDescriptor, connect
from contractum.sources.live.postgres import PostgresSource
from contractum.sources.live.profiles import SourceProfile
from contractum.sources.live.spec import (
    KINDS,
    MAX_PART_CHARS,
    QUERY_KEYS,
    SourceSpec,
    TlsOptions,
    parse_source,
    source_variable,
    split_name,
)

# --- URLs that parse ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "postgresql://alice@db.example:6543/shop",
            SourceSpec("postgres", host="db.example", port=6543, database="shop", username="alice"),
        ),
        (
            "postgres://db.example/shop",
            SourceSpec("postgres", host="db.example", port=5432, database="shop"),
        ),
        (
            "POSTGRESQL://a%40b@[::1]:5432/my%20db",
            SourceSpec("postgres", host="::1", port=5432, database="my db", username="a@b"),
        ),
        (
            "postgresql://ana@db.example:5432/sales?sslmode=require",
            SourceSpec(
                "postgres",
                host="db.example",
                port=5432,
                database="sales",
                username="ana",
                tls=TlsOptions(sslmode="require"),
            ),
        ),
        (
            "postgresql://db.example/sales?sslrootcert=/etc/ssl/corp.pem&sslmode=verify-full",
            SourceSpec(
                "postgres",
                host="db.example",
                port=5432,
                database="sales",
                tls=TlsOptions(sslmode="verify-full", sslrootcert="/etc/ssl/corp.pem"),
            ),
        ),
        (
            "sqlserver://ana@sql.example:1433/sales?auth=entra-sp&trust_server_certificate=true"
            "&tenant_id=t-1&client_id=c-1",
            SourceSpec(
                "sqlserver",
                host="sql.example",
                port=1433,
                database="sales",
                username="ana",
                auth="entra-sp",
                tenant_id="t-1",
                client_id="c-1",
                tls=TlsOptions(trust_server_certificate=True),
            ),
        ),
        (
            "sqlserver://sql.example/sales?trust_server_certificate=false",
            SourceSpec(
                "sqlserver",
                host="sql.example",
                port=1433,
                database="sales",
                tls=TlsOptions(trust_server_certificate=False),
            ),
        ),
        (
            "snowflake://ana@acme-xy12/SALES/PUBLIC?warehouse=WH&role=R&auth=keypair"
            "&private_key_file=/k.p8",
            SourceSpec(
                "snowflake",
                account="acme-xy12",
                database="SALES",
                schema="PUBLIC",
                username="ana",
                warehouse="WH",
                role="R",
                auth="keypair",
                private_key_file="/k.p8",
            ),
        ),
        (
            "snowflake://acme-xy12/SALES",
            SourceSpec("snowflake", account="acme-xy12", database="SALES"),
        ),
        (
            "databricks://dbc-1.cloud.databricks.com/main/sales"
            "?http_path=/sql/1.0/warehouses/abc&auth=pat",
            SourceSpec(
                "databricks",
                host="dbc-1.cloud.databricks.com",
                catalog="main",
                schema="sales",
                http_path="/sql/1.0/warehouses/abc",
                auth="pat",
            ),
        ),
        (
            "databricks:///main/sales",
            SourceSpec("databricks", catalog="main", schema="sales"),
        ),
    ],
)
def test_a_url_of_each_kind_splits_into_its_parts(text: str, expected: SourceSpec) -> None:
    assert parse_source(text) == expected


def test_every_kind_has_a_query_allow_list() -> None:
    assert set(QUERY_KEYS) == set(KINDS)
    assert QUERY_KEYS["postgres"] == {"sslmode", "sslrootcert"}


# --- URLs that are refused ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "--source is empty"),
        ("   ", "--source is empty"),
        ("postgresql://db\x00.example/shop", "control or formatting character"),
        ("postgresql://db.example/sh\u202eop", "control or formatting character"),
        ("postgresql://u%00x@db.example/shop", "user name of --source"),
        ("postgresql://db.example/sh%00op", "path of --source"),
        ("postgresql://db.example/shop?sslrootcert=%07", "query key 'sslrootcert'"),
        ("mysql://db.example/shop", "not supported"),
        ("postgresql://db.example:0/shop", "from 1 to 65535"),
        ("postgresql://db.example:70000/shop", "from 1 to 65535"),
        ("postgresql://db.example:port/shop", "from 1 to 65535"),
        ("postgresql://[::1/shop", "not a valid URL"),
        ("postgresql://db_ex%41mple/shop", "not a host name"),
        ("postgresql://db.example/shop?sslmod=require", "query key 'sslmod'"),
        ("postgresql://db.example/shop?warehouse=WH", "does not take"),
        ("postgresql://db.example/shop?private_key_file=/k.p8", "does not take"),
        ("postgresql://db.example/shop?" + "x" * 60 + "=1", "'xxxxxxxx"),
        ("sqlserver://sql.example/sales?sslmode=require", "does not take"),
        ("postgresql://db.example/shop?sslmode=require&sslmode=disable", "twice"),
        ("postgresql://db.example/shop?sslmode=", "has no value"),
        ("postgresql://db.example/shop?sslmode=strict", "sslmode='strict'"),
        ("postgresql://db.example/shop#frag", "#fragment"),
        ("postgresql:///shop", "has no host"),
        ("postgresql://db.example", "exactly one database"),
        ("postgresql://db.example/a/b", "exactly one database"),
        ("postgresql://db.example/", "empty part in its path"),
        ("sqlserver://sql.example/sales?auth=kerberos", "auth='kerberos'"),
        ("sqlserver://sql.example/sales?trust_server_certificate=maybe", "true or false"),
        ("snowflake://acme:443/SALES", "does not take"),
        ("snowflake:///SALES", "has no account"),
        ("snowflake://acme/SALES/PUBLIC/X", "DATABASE or DATABASE/SCHEMA"),
        ("snowflake://acme/SALES?private_key_file=-----BEGIN%20KEY", "not a key file path"),
        ("databricks://ana@dbc-1.example/main?http_path=/x", "does not take"),
        ("databricks:///main/sales?http_path=/x", "running Databricks Spark session"),
        ("databricks://dbc-1.example", "CATALOG or CATALOG/SCHEMA"),
        ("snowflake://acme/SALES?auth=pat&auth=keypair", "twice"),
    ],
)
def test_a_bad_url_is_a_usage_error(text: str, message: str) -> None:
    with pytest.raises(UsageError, match=message.replace("?", r"\?")):
        parse_source(text)


@pytest.mark.parametrize(
    ("template", "variable"),
    [
        ("postgresql://u:{secret}@db.example/shop", "CONTRACTUM_SOURCE_PASSWORD"),
        ("postgresql://u:@db.example/shop{secret}", "CONTRACTUM_SOURCE_PASSWORD"),
        ("postgresql://db.example/shop?password={secret}", "CONTRACTUM_SOURCE_PASSWORD"),
        ("postgresql://db.example/shop?PWD={secret}", "CONTRACTUM_SOURCE_PASSWORD"),
        ("postgresql://db.example/shop?sslkey={secret}", "CONTRACTUM_SOURCE_TOKEN"),
        ("postgresql://db.example/shop?{secret}_TOKEN", "CONTRACTUM_SOURCE_TOKEN"),
        ("snowflake://acme/DB?api_token={secret}", "CONTRACTUM_SOURCE_TOKEN"),
        ("snowflake://acme/DB?private_key_passphrase={secret}", "CONTRACTUM_SOURCE_KEY_PASSPHRASE"),
        ("sqlserver://sql.example/db?client_secret={secret}", "CONTRACTUM_SOURCE_CLIENT_SECRET"),
        # The secret refusal comes before the unknown-key refusal and before any other check.
        ("databricks:///main?token={secret}&http_path=/x", "CONTRACTUM_SOURCE_TOKEN"),
    ],
)
def test_a_secret_in_the_url_is_refused_without_repeating_it(
    template: str, variable: str, canary_token: str, assert_no_secret: Callable[..., None]
) -> None:
    url = template.format(secret=canary_token)
    with pytest.raises(UsageError) as raised:
        parse_source(url)

    assert variable in (raised.value.hint or "")
    assert "OS keyring (service contractum-source)" in (raised.value.hint or "")
    assert_no_secret(str(raised.value) + (raised.value.hint or ""), canary_token)


@pytest.mark.parametrize(
    ("profile", "variable"),
    [
        (None, "CONTRACTUM_SOURCE_PASSWORD"),
        ("prod-pg", "CONTRACTUM_SOURCE_PROD_PG_PASSWORD"),
        ("Warehouse_2", "CONTRACTUM_SOURCE_WAREHOUSE_2_PASSWORD"),
    ],
)
def test_a_profile_has_its_own_secret_variables(profile: str | None, variable: str) -> None:
    assert source_variable("PASSWORD", profile) == variable


def test_allow_listed_keys_with_a_secret_word_are_not_secrets() -> None:
    spec = parse_source("snowflake://acme/DB?private_key_file=/keys/rsa_key.p8&auth=keypair")
    assert spec.private_key_file == "/keys/rsa_key.p8"


# --- saved profiles -------------------------------------------------------------------------


_PROFILES = {
    "prod-pg": SourceProfile(
        kind="postgres", host="db.example", database="shop", username="ana", sslmode="verify-full"
    ),
    "wh": SourceProfile(
        kind="snowflake", account="acme-xy12", database="SALES", warehouse="WH", auth="pat"
    ),
    "azure": SourceProfile(
        kind="sqlserver",
        host="sql.example",
        port=14330,
        database="db",
        auth="entra-default",
        trust_server_certificate=True,
    ),
    "odd": SourceProfile(kind="postgres", host="db.example", database="shop", warehouse="WH"),
    "port0": SourceProfile(kind="postgres", host="db.example", database="shop", port=0),
    "nodb": SourceProfile(kind="postgres", host="db.example"),
}


def test_a_profile_name_resolves_to_the_profile_parts() -> None:
    assert parse_source("prod-pg", profiles=_PROFILES) == SourceSpec(
        "postgres",
        host="db.example",
        port=5432,
        database="shop",
        username="ana",
        tls=TlsOptions(sslmode="verify-full"),
        profile="prod-pg",
    )
    assert parse_source("wh", profiles=_PROFILES) == SourceSpec(
        "snowflake", account="acme-xy12", database="SALES", warehouse="WH", auth="pat", profile="wh"
    )
    azure = parse_source("azure", profiles=_PROFILES)
    assert (azure.port, azure.auth, azure.tls.trust_server_certificate) == (
        14330,
        "entra-default",
        True,
    )


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("missing", "no saved source profile named 'missing'"),
        ("has space", "database URL or a saved source profile name"),
        ("odd", "sets 'warehouse', which a postgres source does not take"),
        ("port0", "from 1 to 65535"),
        ("nodb", "has no database"),
    ],
)
def test_a_bad_profile_reference_is_a_usage_error(name: str, message: str) -> None:
    with pytest.raises(UsageError, match=message):
        parse_source(name, profiles=_PROFILES)


def test_without_profiles_given_the_profiles_file_is_read(tmp_path: Path) -> None:
    (tmp_path / "config").write_text(
        '[sources.prod-pg]\nkind = "postgres"\nhost = "db.example"\ndatabase = "shop"\n',
        encoding="utf-8",
    )
    spec = parse_source("prod-pg")
    assert (spec.host, spec.database, spec.profile) == ("db.example", "shop", "prod-pg")
    with pytest.raises(UsageError, match="no saved source profile"):
        parse_source("other")


def test_a_kind_without_a_connector_is_refused_before_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contractum.sources.live import CONNECTORS

    monkeypatch.delitem(CONNECTORS, "databricks", raising=False)

    with pytest.raises(UsageError, match="live databricks table is not supported"):
        connect("databricks://adb-1.azuredatabricks.net/main")


# --- table names ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("orders", ("orders",)),
        ("sales.orders", ("sales", "orders")),
        ("shop.sales.orders", ("shop", "sales", "orders")),
        ('"a.b".c', ("a.b", "c")),
        ("`a.b`.c", ("a.b", "c")),
        ("[a.b].c", ("a.b", "c")),
        ('"a""b"', ('a"b',)),
        ("[a]]b]", ("a]b",)),
        ("My Table", ("My Table",)),
        ("x" * MAX_PART_CHARS, ("x" * MAX_PART_CHARS,)),
        ('"' + "y." * 64 + '"', ("y." * 64,)),
    ],
)
def test_a_table_name_splits_quote_aware(text: str, parts: tuple[str, ...]) -> None:
    assert split_name(text) == parts


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "is empty"),
        ("   ", "is empty"),
        ("a.b.c.d", "more than 3 parts"),
        ("x" * (MAX_PART_CHARS + 1), "longer than 128"),
        ('"' + "y" * (MAX_PART_CHARS + 1) + '"', "longer than 128"),
        ("a..b", "empty part"),
        (".a", "empty part"),
        ("a.", "empty part"),
        ('""', "empty part"),
        ("a. .b", "empty part"),
        ('"a"b', "text after a closing quote"),
        ('"ab', "unclosed quote"),
        ('a"b', "quote inside a part"),
        ("a]b", "quote inside a part"),
        ("ord\x00ers", "control or formatting"),
        ("ord\x07ers", "control or formatting"),
        ("ord\x85ers", "control or formatting"),
        ("ord\u202eers", "control or formatting"),
        ("ord​ers", "control or formatting"),
        ("ord ers", "control or formatting"),
    ],
)
def test_a_bad_table_name_is_refused(text: str, message: str) -> None:
    with pytest.raises(UsageError, match=message):
        split_name(text)


_PART = st.text(
    alphabet=st.characters(blacklist_categories=("Cc", "Cf", "Cs", "Zl", "Zp")),
    min_size=1,
    max_size=MAX_PART_CHARS,
).filter(lambda part: bool(part.strip()))


@given(st.lists(_PART, min_size=1, max_size=3))
def test_quoted_parts_round_trip(parts: list[str]) -> None:
    text = ".".join('"' + part.replace('"', '""') + '"' for part in parts)
    assert split_name(text) == tuple(parts)


def _postgres(database: str) -> PostgresSource:
    source = PostgresSource.__new__(PostgresSource)
    descriptor = SourceDescriptor("postgres", "db", 5432, database, None, "none", "test")
    source._adapter = SimpleNamespace(descriptor=descriptor)  # type: ignore[assignment]
    return source


def test_the_postgres_source_splits_with_split_name() -> None:
    source = _postgres("shop")
    assert source._split("orders") == (None, "orders")
    assert source._split('"sales.eu".orders') == ("sales.eu", "orders")
    assert source._split("shop.sales.orders") == ("sales", "orders")
    with pytest.raises(UsageError, match="another database"):
        source._split("other.sales.orders")
    with pytest.raises(UsageError, match="control or formatting"):
        source._split("ord\u202eers")
