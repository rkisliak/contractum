"""The review queue cursor and the review page hints, without a database.

The cursor is strict: one position has exactly one cursor, and anything else (padding, a stray
character, a leading zero, a sign, an upper-case id, another list's cursor) is a 422 at
``/query/cursor``. The hints follow the approve and reject rules: only a pending proposal, only
with ``glossary:approve``; one's own needs ``glossary:approve-own``; approving a lowered
classification needs ``glossary:approve-downgrade``.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from dc_contracts.glossary.models import GlossaryTermVersion
from dc_contracts.glossary.queue import (
    MAX_CURSOR_CHARS,
    PILL_CAP,
    Capabilities,
    capabilities,
    decode_queue_cursor,
    encode_queue_cursor,
)
from dc_core.problems import ProblemError
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.unit

VERSION = uuid.UUID("019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa")
moments = st.datetimes(
    min_value=datetime(1970, 1, 1), max_value=datetime(9999, 12, 31), timezones=st.just(UTC)
)


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


@given(moments, st.uuids())
def test_a_cursor_round_trips_to_the_same_position(moment: datetime, version: uuid.UUID) -> None:
    cursor = encode_queue_cursor(moment, version)
    assert len(cursor) <= MAX_CURSOR_CHARS
    assert decode_queue_cursor(cursor) == (moment, version)


def test_another_time_zone_gives_the_same_cursor_for_the_same_instant() -> None:
    moment = datetime(2026, 12, 1, 9, 30, 0, 123456, tzinfo=UTC)
    shifted = moment.astimezone(timezone(timedelta(hours=2)))
    assert encode_queue_cursor(moment, VERSION) == encode_queue_cursor(shifted, VERSION)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "%%%",
        "x" * (MAX_CURSOR_CHARS + 1),
        _b64(f"p:01:{VERSION}"),
        _b64(f"p:-1:{VERSION}"),
        _b64(f"p:+1:{VERSION}"),
        _b64(f"p:1:{str(VERSION).upper()}"),
        _b64(f"p:1:{VERSION.hex}"),
        _b64(f"p:1{VERSION}"),
        _b64("p:1:"),
        _b64(f"p:{'9' * 19}:{VERSION}"),
        _b64(f"p:{'9' * 18}:{VERSION}"),  # past the last representable date
        _b64(f"n:{VERSION}:basket"),
        _b64(f"v:{VERSION}"),
        _b64(f"h:{VERSION}"),
        encode_queue_cursor(datetime(2026, 1, 1, tzinfo=UTC), VERSION) + "=",
    ],
)
def test_anything_but_the_canonical_cursor_is_a_422(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        decode_queue_cursor(raw)
    assert caught.value.status == 422
    assert caught.value.extensions["errors"] == [
        {"pointer": "/query/cursor", "detail": "cursor is not valid"}
    ]


def test_the_pill_never_counts_past_100() -> None:
    assert PILL_CAP == 100


ME = "local:me"
STEWARD = frozenset({"glossary:read", "glossary:approve"})
ADMIN = STEWARD | {"glossary:approve-own", "glossary:approve-downgrade"}
EDITOR = frozenset({"glossary:read", "glossary:propose"})


def _version(
    *, state: str = "proposed", own: bool = False, lowered: bool = False
) -> GlossaryTermVersion:
    return GlossaryTermVersion(
        state=state, proposed_by=ME if own else "local:someone", classification_lowered=lowered
    )


@pytest.mark.parametrize(
    ("permissions", "own", "lowered", "expected"),
    [
        (STEWARD, False, False, (True, True, None)),
        (STEWARD, True, False, (False, False, "own")),
        (STEWARD, False, True, (False, True, "downgrade")),
        # Own comes first: a steward may not reject their own downgrade either.
        (STEWARD, True, True, (False, False, "own")),
        (ADMIN, False, False, (True, True, None)),
        (ADMIN, True, False, (True, True, None)),
        (ADMIN, False, True, (True, True, None)),
        (ADMIN, True, True, (True, True, None)),
        (EDITOR, False, False, (False, False, None)),
        (EDITOR, True, True, (False, False, None)),
        (frozenset(), False, False, (False, False, None)),
        # approve-own alone (without approve) decides nothing.
        (
            frozenset({"glossary:approve-own", "glossary:approve-downgrade"}),
            True,
            True,
            (False, False, None),
        ),
    ],
)
def test_the_hints_follow_the_approve_and_reject_rules(
    permissions: frozenset[str], own: bool, lowered: bool, expected: tuple[bool, bool, str | None]
) -> None:
    allowed = capabilities(_version(own=own, lowered=lowered), ME, permissions)
    hints = (allowed.can_approve, allowed.can_reject, allowed.approve_blocked_reason)
    assert hints == expected


@pytest.mark.parametrize("state", ["approved", "superseded", "rejected", "withdrawn"])
def test_a_decided_proposal_offers_nothing(state: str) -> None:
    allowed = capabilities(_version(state=state), ME, ADMIN)
    assert allowed == Capabilities(can_approve=False, can_reject=False, approve_blocked_reason=None)
