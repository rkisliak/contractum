"""Publish re-checks glossary bindings under its lock and indexes them (BIND-03, BIND-05, D-R3).

The gate resolves the bound terms strictly before any lock; ``(g4)`` locks the ``glossary_term``
rows FOR SHARE in id order and recomputes them, so a deprecate or approve committed between the
gate and the lock is 409 ``glossary-changed`` with nothing written. A failing lookup is 503
``glossary-unavailable`` and facts over the wire budget 422 ``glossary-facts-too-large``, both
before any lock. ``(g5)`` writes one ``contract_term_binding`` row per binding.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import pytest
from dc_contracts.api import drafts as drafts_api
from dc_contracts.glossary import facts as facts_module

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]
GLOSSARY = "/api/v1/glossary"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str) -> dict[str, Any]:
    return {
        "name": name,
        "meaning": "A business term used in the tests.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }


async def post(stack: Any, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(stack.admin_token), json=body or {}
    )
    assert response.status_code in (200, 201), response.text
    answer: dict[str, Any] = response.json()
    return answer


async def approved_term(stack: Any, folder: str, name: str) -> str:
    me = await stack.identity.get("/api/v1/identity/me", headers=bearer(stack.admin_token))
    term = await post(
        stack, f"/folders/{folder}/terms", term_body(name, str(me.json()["principal_id"]))
    )
    await post(stack, f"/proposals/{term['proposal']['id']}/approve")
    return str(term["id"])


def bound_yaml(*terms: str) -> bytes:
    base = "https://dc.example/api/v1/glossary/terms"
    columns = "".join(
        f"      - name: col{index}\n        logicalType: string\n"
        "        authoritativeDefinitions:\n"
        f"          - type: glossary\n            url: {base}/{term}/versions/1\n"
        for index, term in enumerate(terms)
    )
    return (
        f"apiVersion: v3.2.0\nkind: DataContract\nid: urn:dc:bind:{uuid.uuid4().hex}\n"
        'version: "1.0.0"\nstatus: active\nname: Orders\nschema:\n  - name: orders\n'
        f"    properties:\n{columns}"
    ).encode()


class RacingGate:
    """Wraps the installed gate: after it answers, runs ``act`` once, before publish takes locks."""

    def __init__(self, inner: Any, act: Callable[[], Any]) -> None:
        self._inner = inner
        self._act = act

    async def check(self, *args: Any, **kwargs: Any) -> Any:
        result = await self._inner.check(*args, **kwargs)
        await self._act()
        return result


def draft_state(stack: Any, sql: Sql, draft: str) -> dict[str, Any]:
    return sql(
        stack.contracts_db_url,
        "SELECT state, semver, validation_run_id FROM contract_version WHERE id = %s",
        draft,
    )[0]


def index_rows(stack: Any, sql: Sql, version: str) -> list[dict[str, Any]]:
    return sql(
        stack.contracts_db_url,
        "SELECT term_id::text AS term_id, term_major, resolved_version, pointer, property_pointer,"
        " column_name, backfilled, folder_id::text AS folder_id FROM contract_term_binding"
        " WHERE version_id = %s ORDER BY pointer",
        version,
    )


def unpublished(stack: Any, sql: Sql, draft: str) -> None:
    assert draft_state(stack, sql, draft) == {
        "state": "draft",
        "semver": None,
        "validation_run_id": None,
    }
    assert index_rows(stack, sql, draft) == []


async def test_a_published_version_indexes_every_binding_with_its_resolved_version(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        first = await approved_term(stack, chain.org, "Order Total")
        second = await approved_term(stack, chain.team, "Order Code")
        contract, draft, etag = await stack.create_contract(
            chain.team, bound_yaml(first, second, first)
        )
        published = await stack.publish(contract, draft, etag)
        assert published.status_code == 201, published.text
        pointer = "/schema/0/properties/{}/authoritativeDefinitions/0/url"
        assert index_rows(stack, sql, draft) == sorted(
            [
                {
                    "term_id": term,
                    "term_major": 1,
                    "resolved_version": "1.0",
                    "pointer": pointer.format(index),
                    "property_pointer": f"/schema/0/properties/{index}",
                    "column_name": f"col{index}",
                    "backfilled": False,
                    "folder_id": chain.team,
                }
                for index, term in enumerate((first, second, first))
            ],
            key=lambda row: row["pointer"],
        )


async def test_a_deprecate_between_the_gate_and_the_lock_is_409_and_nothing_is_written(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term = await approved_term(stack, chain.org, "Order Total")
        contract, draft, etag = await stack.create_contract(chain.team, bound_yaml(term))
        published_before = sql(
            stack.contracts_db_url,
            "SELECT count(*) AS n FROM outbox WHERE action = 'contract.version_published'",
        )[0]["n"]

        async def deprecate() -> None:
            await post(stack, f"/terms/{term}/deprecate")

        real_gate = stack.contracts_app.state.publish_gate
        stack.contracts_app.state.publish_gate = RacingGate(real_gate, deprecate)
        try:
            raced = await stack.publish(contract, draft, etag)
        finally:
            stack.contracts_app.state.publish_gate = real_gate
        assert raced.status_code == 409, raced.text
        assert raced.json()["type"] == "urn:dc:problem:glossary-changed"
        unpublished(stack, sql, draft)
        assert (
            sql(
                stack.contracts_db_url,
                "SELECT count(*) AS n FROM outbox WHERE action = 'contract.version_published'",
            )[0]["n"]
            == published_before
        )

        # The retry validates against the deprecated term and records that version.
        retried = await stack.publish(contract, draft, etag)
        assert retried.status_code == 201, retried.text
        assert [row["resolved_version"] for row in index_rows(stack, sql, draft)] == ["1.0"]


async def test_two_publishes_binding_one_term_share_the_lock(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term = await approved_term(stack, chain.org, "Order Total")
        first = await stack.create_contract(chain.team, bound_yaml(term))
        second = await stack.create_contract(chain.team, bound_yaml(term))
        answers = await asyncio.gather(stack.publish(*first), stack.publish(*second))
        assert [answer.status_code for answer in answers] == [201, 201], [
            answer.text for answer in answers
        ]
        for _contract, draft, _etag in (first, second):
            assert len(index_rows(stack, sql, draft)) == 1


async def test_a_failing_term_lookup_is_503_and_nothing_is_written(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term = await approved_term(stack, chain.org, "Order Total")
        contract, draft, etag = await stack.create_contract(chain.team, bound_yaml(term))

        def broken(*_args: Any) -> Any:
            async def _resolve(_session: Any) -> Any:
                raise RuntimeError("glossary tables unreadable")

            return _resolve

        monkeypatch.setattr(drafts_api, "draft_term_resolver", broken)
        refused = await stack.publish(contract, draft, etag)
        assert refused.status_code == 503, refused.text
        body = refused.json()
        assert body["type"] == "urn:dc:problem:glossary-unavailable"
        assert "unreadable" not in refused.text
        unpublished(stack, sql, draft)


async def test_facts_over_the_wire_budget_are_422_and_nothing_is_written(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        term = await approved_term(stack, chain.org, "Order Total")
        contract, draft, etag = await stack.create_contract(chain.team, bound_yaml(term))
        monkeypatch.setattr(facts_module, "TERM_WIRE_MAX_BYTES", 16)
        refused = await stack.publish(contract, draft, etag)
        assert refused.status_code == 422, refused.text
        assert refused.json()["type"] == "urn:dc:problem:glossary-facts-too-large"
        unpublished(stack, sql, draft)


async def test_a_term_approved_for_a_column_between_the_gate_and_the_lock_is_409(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        bound = await approved_term(stack, chain.org, "Order Total")
        # col0 is bound; the second column matches no term yet.
        document = bound_yaml(bound) + b"      - name: gross_margin\n        logicalType: string\n"
        contract, draft, etag = await stack.create_contract(chain.team, document)

        async def approve() -> None:
            await approved_term(stack, chain.org, "Gross Margin")

        real_gate = stack.contracts_app.state.publish_gate
        stack.contracts_app.state.publish_gate = RacingGate(real_gate, approve)
        try:
            raced = await stack.publish(contract, draft, etag)
        finally:
            stack.contracts_app.state.publish_gate = real_gate
        assert raced.status_code == 409, raced.text
        assert raced.json()["type"] == "urn:dc:problem:glossary-changed"
        unpublished(stack, sql, draft)
        # The retry is judged with the new term known.
        retried = await stack.publish(contract, draft, etag)
        assert retried.status_code == 201, retried.text
