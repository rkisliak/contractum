"""The breaking glossary term notice without a database (IMPC-03, D-R8).

``_term_version`` reads the approval event strictly, ``plan_term_notices`` builds one digest per
card (at most 20 contracts by id, ``more`` past that, identifiers only), and ``materialise_rows``
writes a large audience in statements of at most ``MATERIALISE_BATCH`` cards. A minor or new-term
approval returns before the database is asked.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from dc_contracts.notices import (
    EVENT_HANDLERS,
    MATERIALISE_BATCH,
    MAX_TERM_NOTICE_CONTRACTS,
    TERM_BREAKING_EVENT_TYPE,
    InvalidNoticeEvent,
    TermAudienceRow,
    handle_payload,
    materialise_rows,
    plan_term_notices,
)
from dc_contracts.settings import ContractsSettings
from dc_core.events import subject_for
from pydantic import SecretStr

pytestmark = pytest.mark.unit

DB = "postgresql+psycopg://nobody:nobody@127.0.0.1:1/never"
SETTINGS = ContractsSettings(database_url=SecretStr(DB))
TERM = str(uuid.uuid4())
APPROVED = "glossary_term.version_approved"
WHEN = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


class _NoQuerySession:
    async def __aenter__(self) -> _NoQuerySession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def begin(self) -> _NoQuerySession:
        return self

    async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("no query expected")


class _Scalar:
    def __init__(self, value: int) -> None:
        self._value = value

    def scalar_one(self) -> int:
        return self._value


class _RecordingSession:
    """Answers every statement with the number of cards it was given, and records the params."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(self, _statement: Any, params: dict[str, Any]) -> _Scalar:
        self.calls.append(params)
        return _Scalar(len(params["card_ids"]))


def _event(
    after: dict[str, Any] | None,
    *,
    aggregate_type: str = "glossary_term",
    service: str = "contracts",
) -> tuple[bytes, str]:
    envelope = {
        "event_id": str(uuid.uuid4()),
        "occurred_at": WHEN.isoformat(),
        "service": service,
        "aggregate_type": aggregate_type,
        "aggregate_id": TERM,
        "action": APPROVED,
        "before": None,
        "after": after,
    }
    return json.dumps(envelope).encode(), subject_for(service, aggregate_type, APPROVED)


async def _handle(payload: bytes, subject: str) -> int:
    return await handle_payload(
        cast(Any, _NoQuerySession), payload, subject=subject, settings=SETTINGS
    )


def test_the_approval_action_has_the_term_handler() -> None:
    assert [handler.__name__ for handler in EVENT_HANDLERS[APPROVED]] == ["_term_breaking_approved"]


@pytest.mark.parametrize("change_type", ["minor", "new"])
async def test_a_minor_or_new_approval_notifies_nobody(change_type: str) -> None:
    major = 1 if change_type == "new" else 2
    payload, subject = _event({"version": {"change_type": change_type, "major": major}})
    assert await _handle(payload, subject) == 0


@pytest.mark.parametrize(
    "after",
    [
        None,
        {"version": "2.0"},
        {"version": {"major": 3}},
        {"version": {"change_type": "huge", "major": 3}},
        {"version": {"change_type": "breaking", "major": "3"}},
        {"version": {"change_type": "breaking", "major": True}},
        {"version": {"change_type": "breaking", "major": 0}},
        {"version": {"change_type": "breaking", "major": 1}},
    ],
)
async def test_a_malformed_approval_is_invalid(after: dict[str, Any] | None) -> None:
    payload, subject = _event(after)
    with pytest.raises(InvalidNoticeEvent):
        await _handle(payload, subject)


async def test_an_approval_with_another_aggregate_or_term_id_is_invalid() -> None:
    payload, subject = _event(
        {"version": {"change_type": "breaking", "major": 3}}, aggregate_type="glossary_import"
    )
    with pytest.raises(InvalidNoticeEvent, match="glossary term"):
        await _handle(payload, subject)
    envelope = json.loads(_event({"version": {"change_type": "breaking", "major": 3}})[0])
    envelope["aggregate_id"] = "not-a-uuid"
    payload = json.dumps(envelope).encode()
    subject = subject_for("contracts", "glossary_term", APPROVED)
    with pytest.raises(InvalidNoticeEvent, match="term id"):
        await _handle(payload, subject)


async def test_an_approval_from_another_service_is_invalid() -> None:
    payload, subject = _event(
        {"version": {"change_type": "breaking", "major": 3}}, service="identity"
    )
    with pytest.raises(InvalidNoticeEvent, match="contracts service"):
        await _handle(payload, subject)


def _contract(n: int) -> uuid.UUID:
    return uuid.UUID(int=(1 << 120) + n)


def test_each_card_gets_one_digest_of_its_own_contracts_in_id_order() -> None:
    term = uuid.UUID(TERM)
    rows = [
        TermAudienceRow("card-b", _contract(2), "urn:two", ("1.10.0", "1.2.0")),
        TermAudienceRow("card-a", _contract(3), "urn:three", ("2.0.0",)),
        TermAudienceRow("card-b", _contract(1), "urn:one", ("1.0.0",)),
    ]
    planned = plan_term_notices(rows, term_id=term, new_major=3)
    assert [(card, contract) for card, contract, _ in planned] == [
        ("card-a", _contract(3)),
        ("card-b", _contract(1)),
    ]
    assert planned[1][2] == {
        "contract": {"id": str(_contract(1)), "odcs_id": "urn:one"},
        "term_id": TERM,
        "old_major": 2,
        "new_major": 3,
        "contracts": [
            {"contract_id": str(_contract(1)), "odcs_id": "urn:one", "versions": ["1.0.0"]},
            {
                "contract_id": str(_contract(2)),
                "odcs_id": "urn:two",
                # SemVer precedence, not text order.
                "versions": ["1.2.0", "1.10.0"],
            },
        ],
        "more": False,
    }
    assert planned[0][2]["contracts"] == [
        {"contract_id": str(_contract(3)), "odcs_id": "urn:three", "versions": ["2.0.0"]}
    ]


def test_a_digest_lists_at_most_twenty_contracts_and_flags_more() -> None:
    rows = [
        TermAudienceRow("card", _contract(n), f"urn:{n}", ("1.0.0",))
        for n in range(MAX_TERM_NOTICE_CONTRACTS + 1, 0, -1)
    ]
    ((_, contract, payload),) = plan_term_notices(rows, term_id=uuid.UUID(TERM), new_major=2)
    assert contract == _contract(1)
    assert len(payload["contracts"]) == MAX_TERM_NOTICE_CONTRACTS
    assert [entry["odcs_id"] for entry in payload["contracts"]] == [
        f"urn:{n}" for n in range(1, MAX_TERM_NOTICE_CONTRACTS + 1)
    ]
    assert payload["more"] is True


def test_a_digest_payload_carries_identifiers_majors_and_semver_only() -> None:
    rows = [TermAudienceRow("card", _contract(1), "urn:one", ("1.0.0",))]
    ((_, _, payload),) = plan_term_notices(rows, term_id=uuid.UUID(TERM), new_major=2)
    assert set(payload) == {"contract", "term_id", "old_major", "new_major", "contracts", "more"}
    assert set(payload["contracts"][0]) == {"contract_id", "odcs_id", "versions"}
    assert "name" not in json.dumps(payload)
    assert "meaning" not in json.dumps(payload)


async def test_1200_cards_are_written_in_three_statements_of_at_most_500() -> None:
    session = _RecordingSession()
    rows = [
        (str(uuid.UUID(int=n)), _contract(n), {"contract": {"id": str(_contract(n))}})
        for n in range(1200)
    ]
    created = await materialise_rows(
        cast(Any, session),
        event_type=TERM_BREAKING_EVENT_TYPE,
        rows=rows,
        dedupe_key="event:x:term-breaking",
        occurred_at=WHEN,
    )
    assert created == 1200
    assert [len(call["card_ids"]) for call in session.calls] == [500, 500, 200]
    assert MATERIALISE_BATCH == 500
    first = session.calls[0]
    assert len(first["contract_ids"]) == len(first["payloads"]) == 500
    assert json.loads(first["payloads"][0]) == rows[0][2]
    assert {call["dedupe_key"] for call in session.calls} == {"event:x:term-breaking"}


async def test_materialise_rows_keeps_one_row_per_card_and_writes_nothing_for_none() -> None:
    session = _RecordingSession()
    card = str(uuid.uuid4())
    created = await materialise_rows(
        cast(Any, session),
        event_type=TERM_BREAKING_EVENT_TYPE,
        rows=[(card, _contract(1), {"n": 1}), (card, _contract(2), {"n": 2})],
        dedupe_key="k",
        occurred_at=WHEN,
    )
    assert created == 1
    assert session.calls[0]["contract_ids"] == [str(_contract(1))]
    empty = _RecordingSession()
    assert (
        await materialise_rows(
            cast(Any, empty),
            event_type=TERM_BREAKING_EVENT_TYPE,
            rows=[],
            dedupe_key="k",
            occurred_at=WHEN,
        )
        == 0
    )
    assert empty.calls == []


async def test_materialise_rows_refuses_document_content() -> None:
    session = cast(Any, _RecordingSession())
    rows = [("card", _contract(1), {"description": "x"})]
    with pytest.raises(ValueError, match="must not carry"):
        await materialise_rows(
            session,
            event_type=TERM_BREAKING_EVENT_TYPE,
            rows=rows,
            dedupe_key="k",
            occurred_at=WHEN,
        )
