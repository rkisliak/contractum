"""``parse_source``: the parts of a source URL, and the refusals that keep secrets out of it."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from contractum.errors import UsageError
from contractum.sources.live.spec import SourceSpec, parse_source


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "postgresql://alice@db.example:6543/shop",
            SourceSpec("postgres", "db.example", 6543, "shop", "alice"),
        ),
        ("postgres://db.example/shop", SourceSpec("postgres", "db.example", 5432, "shop", None)),
        (
            "POSTGRESQL://a%40b@[::1]:5432/my%20db",
            SourceSpec("postgres", "::1", 5432, "my db", "a@b"),
        ),
    ],
)
def test_a_postgres_url_splits_into_its_parts(text: str, expected: SourceSpec) -> None:
    assert parse_source(text) == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "--source is empty"),
        ("   ", "--source is empty"),
        ("shop", "must be a database URL"),
        ("postgresql://db\x00.example/shop", "control character"),
        ("mysql://db.example/shop", "not supported"),
        ("postgresql://db.example:99999/shop", "not a valid URL"),
        ("postgresql://db.example/shop?sslmode=require", "takes no query options"),
        ("postgresql://db.example/shop#frag", "#fragment"),
        ("postgresql:///shop", "has no host"),
        ("postgresql://db.example", "exactly one database"),
        ("postgresql://db.example/a/b", "exactly one database"),
    ],
)
def test_a_bad_url_is_a_usage_error(text: str, message: str) -> None:
    with pytest.raises(UsageError, match=message):
        parse_source(text)


@pytest.mark.parametrize(
    "template",
    [
        "postgresql://u:{secret}@db.example/shop",
        "postgresql://u:@db.example/shop{secret}",
        "postgresql://db.example/shop?password={secret}",
        "postgresql://db.example/shop?sslkey={secret}",
        "postgresql://db.example/shop?{secret}_TOKEN",
    ],
)
def test_a_secret_in_the_url_is_refused_without_repeating_it(
    template: str, canary_token: str, assert_no_secret: Callable[..., None]
) -> None:
    with pytest.raises(UsageError) as raised:
        parse_source(template.format(secret=canary_token))

    assert "CONTRACTUM_SOURCE_PASSWORD" in (raised.value.hint or "")
    assert_no_secret(str(raised.value) + (raised.value.hint or ""), canary_token)
