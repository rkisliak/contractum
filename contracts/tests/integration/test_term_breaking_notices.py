"""IMPC-03 (D-R8): a breaking term approval notifies the cards pinned to versions bound to it.

The approval writes its one ``glossary_term.version_approved`` outbox event and nothing else. The
notice consumer (reached through ``Stack.pump_notices``) reads the audience from the where-used
index: active pins on published versions bound to the term's previous major. Each card gets one
``glossary.term.breaking_approved`` digest of its own contracts, with a delivery per enabled
channel, exactly once. A minor approval notifies nobody; a large audience is written in statements
of at most 500 cards inside one transaction.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest
from sqlalchemy import event

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]
GLOSSARY = "/api/v1/glossary"
TERM_NOTICE = "glossary.term.breaking_approved"
APPROVED = "glossary_term.version_approved"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def post(stack: Any, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(stack.admin_token), json=body or {}
    )
    assert response.status_code in (200, 201), response.text
    answer: dict[str, Any] = response.json()
    return answer


async def term_body(stack: Any, name: str, meaning: str) -> dict[str, Any]:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    return {
        "name": name,
        "meaning": meaning,
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": str(me.json()["principal_id"])},
    }


async def approved_term(stack: Any, folder: str, name: str) -> tuple[str, dict[str, Any]]:
    body = await term_body(stack, name, "A business term used in the tests.")
    term = await post(stack, f"/folders/{folder}/terms", body)
    await post(stack, f"/proposals/{term['proposal']['id']}/approve")
    return str(term["id"]), body


async def approve_change(
    stack: Any, term: str, body: dict[str, Any], meaning: str, change_type: str
) -> dict[str, Any]:
    """Propose a meaning change and approve it as ``change_type``; returns the new body."""
    changed = {**body, "meaning": meaning}
    proposal = await post(stack, f"/terms/{term}/proposals", changed)
    decided = await post(
        stack, f"/proposals/{proposal['proposal']['id']}/approve", {"change_type": change_type}
    )
    assert decided["current_version"]["change_type"] == change_type
    return changed


def bound_yaml(term: str, major: int = 1) -> bytes:
    url = f"https://dc.example/api/v1/glossary/terms/{term}/versions/{major}"
    return (
        f"apiVersion: v3.2.0\nkind: DataContract\nid: urn:dc:tn:{uuid.uuid4().hex}\n"
        'version: "1.0.0"\nstatus: active\nname: Orders\nschema:\n  - name: orders\n'
        "    properties:\n      - name: total\n        logicalType: string\n"
        "        authoritativeDefinitions:\n"
        f"          - type: glossary\n            url: {url}\n"
    ).encode()


async def bound_contract(stack: Any, team: str, term: str, major: int = 1) -> str:
    contract, draft, etag = await stack.create_contract(team, bound_yaml(term, major))
    published = await stack.publish(contract, draft, etag)
    assert published.status_code == 201, published.text
    return contract


async def pinned_card(stack: Any, team: str, *contracts: str, email: bool = False) -> str:
    card = await stack.create_card(team, email_enabled=email)
    for contract in contracts:
        pinned = await stack.subscribe(card["id"], contract, "1.0.0")
        assert pinned.status_code in (200, 201), pinned.text
    return str(card["id"])


def term_notices(stack: Any, sql: Sql, card: str | None = None) -> list[dict[str, Any]]:
    query = (
        "SELECT id::text AS id, card_id::text AS card_id, contract_id::text AS contract_id,"
        " version_id, payload, dedupe_key FROM card_notice WHERE event_type = %s"
    )
    params: list[Any] = [TERM_NOTICE]
    if card is not None:
        query += " AND card_id = %s"
        params.append(card)
    return sql(stack.contracts_db_url, query + " ORDER BY id", *params)


def channels(stack: Any, sql: Sql, notice: str) -> list[str]:
    rows = sql(
        stack.contracts_db_url,
        "SELECT channel FROM card_notice_delivery WHERE notice_id = %s ORDER BY channel",
        notice,
    )
    return [row["channel"] for row in rows]


def last_approval(stack: Any, sql: Sql) -> dict[str, Any]:
    return sql(
        stack.contracts_db_url,
        "SELECT event_id, after FROM outbox WHERE action = %s ORDER BY id DESC LIMIT 1",
        APPROVED,
    )[0]


def odcs_of(stack: Any, sql: Sql, contract: str) -> str:
    return str(
        sql(stack.contracts_db_url, "SELECT odcs_id FROM contract WHERE id = %s", contract)[0][
            "odcs_id"
        ]
    )


async def test_a_breaking_approval_notifies_only_the_cards_pinned_to_the_previous_major(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term, body = await approved_term(stack, chain.org, "Order Total")
        first = await bound_contract(stack, chain.team, term)
        unbound, _ = await stack.publish_versions(chain.team, ["1.0.0"])
        bound_card = await pinned_card(stack, chain.team, first, email=True)
        unbound_card = await pinned_card(stack, chain.team, unbound)
        await stack.pump_notices()
        mark = sql(stack.contracts_db_url, "SELECT max(id) AS id FROM outbox")[0]["id"]

        # 1.0 -> 2.0: the proposal and the approval write one event each and no notice; the
        # consumer writes the notice.
        body = await approve_change(stack, term, body, "The order total, tax included.", "breaking")
        written = sql(
            stack.contracts_db_url, "SELECT action FROM outbox WHERE id > %s ORDER BY id", mark
        )
        assert [row["action"] for row in written] == ["glossary_term.version_proposed", APPROVED]
        assert term_notices(stack, sql) == []
        assert await stack.pump_notices() == 1
        (notice,) = term_notices(stack, sql, bound_card)
        approval = last_approval(stack, sql)
        assert notice["dedupe_key"] == f"event:{approval['event_id']}:term-breaking"
        assert notice["contract_id"] == first
        assert notice["version_id"] is None
        assert notice["payload"] == {
            "contract": {"id": first, "odcs_id": odcs_of(stack, sql, first)},
            "term_id": term,
            "old_major": 1,
            "new_major": 2,
            "contracts": [
                {"contract_id": first, "odcs_id": odcs_of(stack, sql, first), "versions": ["1.0.0"]}
            ],
            "more": False,
        }
        assert "Order Total" not in str(notice["payload"])
        assert channels(stack, sql, notice["id"]) == ["email"]
        assert term_notices(stack, sql, unbound_card) == []

        # A redelivered event creates nothing new.
        assert await stack.replay_event(approval["event_id"]) == 0
        assert len(term_notices(stack, sql)) == 1
        deliveries = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM card_notice_delivery")[
            0
        ]["n"]
        assert await stack.replay_event(approval["event_id"]) == 0
        assert (
            sql(stack.contracts_db_url, "SELECT count(*) AS n FROM card_notice_delivery")[0]["n"]
            == deliveries
        )

        # A version bound to major 2, then a minor approval (2.1): nobody is told.
        second = await bound_contract(stack, chain.team, term, major=2)
        major_two_card = await pinned_card(stack, chain.team, second)
        await stack.pump_notices()
        body = await approve_change(stack, term, body, "The order total with tax.", "minor")
        assert await stack.pump_notices() == 0
        assert len(term_notices(stack, sql)) == 1

        # 2.1 -> 3.0: only the card pinned to the major-2 version; the major-1 pin is not told.
        await approve_change(stack, term, body, "The order total before discounts.", "breaking")
        assert await stack.pump_notices() == 1
        (third,) = term_notices(stack, sql, major_two_card)
        assert (third["payload"]["old_major"], third["payload"]["new_major"]) == (2, 3)
        assert [entry["contract_id"] for entry in third["payload"]["contracts"]] == [second]
        assert channels(stack, sql, third["id"]) == []
        assert len(term_notices(stack, sql, bound_card)) == 1


async def test_a_digest_lists_twenty_contracts_by_id_and_flags_more(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term, body = await approved_term(stack, chain.org, "Order Code")
        contracts = [await bound_contract(stack, chain.team, term) for _ in range(21)]
        card = await pinned_card(stack, chain.team, *contracts)
        other = await pinned_card(stack, chain.team, contracts[0])
        await stack.pump_notices()

        await approve_change(stack, term, body, "The order code, upper case.", "breaking")
        assert await stack.pump_notices() == 2
        (digest,) = term_notices(stack, sql, card)
        by_id = sorted(contracts, key=lambda value: uuid.UUID(value).int)
        assert digest["contract_id"] == by_id[0]
        assert [entry["contract_id"] for entry in digest["payload"]["contracts"]] == by_id[:20]
        assert digest["payload"]["more"] is True
        # The other card sees only its own contract.
        (own,) = term_notices(stack, sql, other)
        assert [entry["contract_id"] for entry in own["payload"]["contracts"]] == [contracts[0]]
        assert own["payload"]["more"] is False


async def test_an_ended_pin_an_archived_card_and_an_unpublished_version_are_not_told(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term, body = await approved_term(stack, chain.org, "Order Date")
        ended = await bound_contract(stack, chain.team, term)
        archived = await bound_contract(stack, chain.team, term)
        ended_card = await pinned_card(stack, chain.team, ended)
        archived_card = await pinned_card(stack, chain.team, archived)
        subscription = sql(
            stack.contracts_db_url,
            "SELECT id::text AS id FROM card_subscription WHERE card_id = %s",
            ended_card,
        )[0]["id"]
        unsubscribed = await stack.client.post(
            f"/api/v1/contracts/cards/{ended_card}/subscriptions/{subscription}/unsubscribe",
            headers=bearer(stack.admin_token),
        )
        assert unsubscribed.status_code in (200, 204), unsubscribed.text
        gone = await stack.client.post(
            f"/api/v1/contracts/cards/{archived_card}/archive", headers=bearer(stack.admin_token)
        )
        assert gone.status_code in (200, 204), gone.text
        await stack.pump_notices()

        await approve_change(stack, term, body, "The order date in UTC.", "breaking")
        assert await stack.pump_notices() == 0
        assert term_notices(stack, sql) == []


async def test_1200_cards_are_written_in_three_statements_in_one_transaction(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term, body = await approved_term(stack, chain.org, "Order Weight")
        contract = await bound_contract(stack, chain.team, term)
        card = await pinned_card(stack, chain.team, contract)
        prefix = f"clone-{uuid.uuid4().hex[:6]}-"
        # 1199 more cards with the same pin, cloned in SQL (creating them through the API would
        # only slow the test down).
        sql(
            stack.contracts_db_url,
            "INSERT INTO subscriber_card SELECT (jsonb_populate_record(k, jsonb_build_object("
            "'id', uuidv7(), 'name', %s || g))).* FROM subscriber_card k,"
            " generate_series(1, 1199) g WHERE k.id = %s",
            prefix,
            card,
        )
        sql(
            stack.contracts_db_url,
            "INSERT INTO card_subscription SELECT (jsonb_populate_record(s, jsonb_build_object("
            "'id', uuidv7(), 'card_id', k.id))).* FROM card_subscription s, subscriber_card k"
            " WHERE s.card_id = %s AND k.name LIKE %s",
            card,
            prefix + "%",
        )
        await stack.pump_notices()

        engine = stack.contracts_app.state.session_factory.kw["bind"].sync_engine
        statements: list[str] = []

        def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
            if "INSERT INTO card_notice\n" in statement or "INSERT INTO card_notice " in statement:
                statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            await approve_change(stack, term, body, "The order weight in grams.", "breaking")
            assert await stack.pump_notices() == 1200
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert len(statements) == 3
        rows = sql(
            stack.contracts_db_url,
            "SELECT count(*) AS n, count(DISTINCT xmin::text) AS transactions FROM card_notice"
            " WHERE event_type = %s",
            TERM_NOTICE,
        )[0]
        assert rows == {"n": 1200, "transactions": 1}


async def test_a_binding_to_a_term_outside_the_folder_chain_is_told_nothing(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        sibling = await stack.team_in_org(chain.org, "sibling")
        term, body = await approved_term(stack, sibling, "Sibling Total")
        outside = await bound_contract(stack, chain.team, term)
        await pinned_card(stack, chain.team, outside)
        await stack.pump_notices()
        await approve_change(stack, term, body, "Another meaning entirely.", "breaking")
        await stack.pump_notices()
        assert term_notices(stack, sql) == []
