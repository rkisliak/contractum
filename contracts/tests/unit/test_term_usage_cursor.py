"""The keyset cursors of the bound-meaning reads (IMPC-01, IMPC-04): strict, opaque, no count."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from dc_contracts.glossary import usage
from dc_contracts.impact import parse_cursor
from dc_contracts.search import encode_cursor
from dc_core.problems import ProblemError
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.unit


@given(st.uuids())
def test_a_cursor_round_trips_to_the_same_contract_id(contract_id: uuid.UUID) -> None:
    assert parse_cursor(encode_cursor(contract_id), "/query/cursor") == contract_id


def test_no_cursor_is_the_first_page() -> None:
    assert parse_cursor(None, "/query/cursor") is None


@pytest.mark.parametrize(
    "raw",
    ["", "not-a-cursor", "%%%", encode_cursor(uuid.uuid4()) + "=", "bjo" * 10],
)
def test_a_malformed_cursor_is_a_422_at_the_query_parameter(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        parse_cursor(raw, "/query/cursor")
    assert caught.value.status == 422
    assert caught.value.extensions["errors"] == [
        {"pointer": "/query/cursor", "detail": "cursor is not valid"}
    ]


def test_a_full_page_gets_a_cursor_after_its_last_row_only_when_more_were_found() -> None:
    ids = sorted(uuid.uuid4() for _ in range(4))
    page, cursor = usage._page_ids(ids, 3)
    assert page == ids[:3]
    assert cursor == encode_cursor(ids[2])
    page, cursor = usage._page_ids(ids[:3], 3)
    assert page == ids[:3]
    assert cursor is None
    assert usage._page_ids([], 3) == ([], None)


def test_the_page_limits_are_the_documented_ones() -> None:
    assert usage.WHERE_USED_PAGE_SIZE == 50
    assert usage.MAX_WHERE_USED_PAGE_SIZE == 100
    assert usage.MAX_OLDER_VERSIONS == 20
    assert usage.UPDATES_PAGE_SIZE == 50


async def test_a_version_without_term_bindings_has_no_meanings_and_asks_nothing() -> None:
    async def load_scopes() -> Any:
        raise AssertionError("no scopes are needed without bindings")

    version = SimpleNamespace(document={"schema": []})
    meanings = await usage.version_meanings(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        version,  # type: ignore[arg-type]
        load_scopes,
    )
    assert meanings == []
