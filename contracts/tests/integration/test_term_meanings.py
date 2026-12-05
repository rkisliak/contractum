"""The meanings of a published version in one call (IMPC-05, T-22-22, T-22-24).

``GET /api/v1/contracts/contracts/{contract_id}/versions/{ref}/meanings`` answers every bound
column with the term version it resolved to at publish (``recorded``) and the term's state today.
The name, meaning, logical type and classification appear only for a term the caller may read;
otherwise ``available`` is false and the four fields are null. An unpublished version is the
404 a published-only reader gets for its document, and every 200 records one access event like a
document read.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from dc_auth.authorizer import FolderScope
from dc_core.access import AccessLog
from dc_core.events import PublishAck

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]
GLOSSARY = "/api/v1/glossary"
CONTRACTS = "/api/v1/contracts/contracts"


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


async def approved_term(
    stack: Any, folder: str, name: str, meaning: str
) -> tuple[str, dict[str, Any]]:
    body = await term_body(stack, name, meaning)
    term = await post(stack, f"/folders/{folder}/terms", body)
    await post(stack, f"/proposals/{term['proposal']['id']}/approve")
    return str(term["id"]), body


def bound_yaml(odcs_id: str, version: str, *bindings: tuple[str, str, int]) -> bytes:
    """A contract whose columns ``(column, term id, major)`` each bind one term."""
    lines = [
        "apiVersion: v3.2.0",
        "kind: DataContract",
        f"id: {odcs_id}",
        f'version: "{version}"',
        "status: active",
        "name: Orders",
        "schema:",
        "  - name: orders",
        "    properties:",
    ]
    for column, term, major in bindings:
        url = f"https://dc.example/api/v1/glossary/terms/{term}/versions/{major}"
        lines += [
            f"      - name: {column}",
            "        logicalType: string",
            "        authoritativeDefinitions:",
            "          - type: glossary",
            f"            url: {url}",
        ]
    return ("\n".join(lines) + "\n").encode()


@dataclass
class RecordingPublisher:
    messages: list[tuple[str, bytes, str]] = field(default_factory=list)

    async def publish(self, subject: str, payload: bytes, *, msg_id: str) -> PublishAck:
        self.messages.append((subject, payload, msg_id))
        return PublishAck(duplicate=False)

    async def close(self) -> None:
        return None


@asynccontextmanager
async def recording(stack: Any) -> AsyncIterator[tuple[RecordingPublisher, AccessLog]]:
    publisher = RecordingPublisher()
    log = AccessLog(publisher, flush_s=0.05)
    task = asyncio.create_task(log.run())
    stack.contracts_app.state.access_log = log
    try:
        yield publisher, log
    finally:
        stack.contracts_app.state.access_log = None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def settle(publisher: RecordingPublisher, log: AccessLog) -> list[dict[str, Any]]:
    for _ in range(100):
        if log.pending == 0:
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.15)
    return [json.loads(payload) for _, payload, _ in publisher.messages]


class GlossaryBlind:
    """Delegates to the real authorizer but answers empty glossary scopes: a caller who may read
    the contract and no term (no current role is like that; the rule must still hold)."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def check(
        self, principal: Any, permission: str, folder_id: Any = None, *, fresh: bool = False
    ) -> Any:
        return await self._inner.check(principal, permission, folder_id, fresh=fresh)

    async def grantees(self, principal: Any) -> Any:
        return await self._inner.grantees(principal)

    async def check_members(self, principal: Any, folder_id: Any, members: Any) -> Any:
        return await self._inner.check_members(principal, folder_id, members)

    async def accessible_folders(self, principal: Any, permission: str) -> FolderScope:
        if permission.startswith("glossary:"):
            return FolderScope(all=False)
        scope: FolderScope = await self._inner.accessible_folders(principal, permission)
        return scope

    async def accessible_folders_with_ancestors(
        self, principal: Any, permission: str
    ) -> tuple[FolderScope, frozenset[uuid.UUID]]:
        if permission.startswith("glossary:"):
            return FolderScope(all=False), frozenset()
        answer: tuple[
            FolderScope, frozenset[uuid.UUID]
        ] = await self._inner.accessible_folders_with_ancestors(principal, permission)
        return answer


async def test_a_reader_gets_every_bound_column_with_its_recorded_meaning(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        total, _ = await approved_term(stack, chain.org, "Order Total", "What the order costs.")
        status, _ = await approved_term(stack, chain.project, "Order State", "Where it is.")
        odcs = f"urn:dc:meanings:{uuid.uuid4().hex}"
        body = bound_yaml(odcs, "1.0.0", ("total", total, 1), ("state", status, 1))
        contract, draft, etag = await stack.create_contract(chain.team, body)
        published = await stack.publish(contract, draft, etag)
        assert published.status_code == 201, published.text
        reader, principal = stack.token("meanings-reader")
        stack.grant_sql(principal, "consumer", chain.team)
        async with recording(stack) as (publisher, log):
            answer = await stack.client.get(
                f"{CONTRACTS}/{contract}/versions/latest/meanings", headers=bearer(reader)
            )
            assert answer.status_code == 200, answer.text
            envelopes = await settle(publisher, log)
        meanings = answer.json()
        assert meanings["semver"] == "1.0.0"
        assert [b["column"] for b in meanings["bindings"]] == ["total", "state"]
        first = meanings["bindings"][0]
        assert first == {
            "pointer": "/schema/0/properties/0",
            "binding_pointer": "/schema/0/properties/0/authoritativeDefinitions/0/url",
            "column": "total",
            "term_id": total,
            "major": 1,
            "version": "1.0",
            "recorded": True,
            "state": "approved",
            "available": True,
            "name": "Order Total",
            "meaning": "What the order costs.",
            "logical_type": "string",
            "classification": "internal",
        }
        # One access event like a document read, with the resolved ref and no content.
        assert len(envelopes) == 1
        detail = envelopes[0]["detail"]
        assert detail["contract_id"] == contract
        assert detail["ref"] == "latest"
        assert detail["semver"] == "1.0.0"
        assert detail["media_type"] == "application/json"
        # By SemVer too.
        by_semver = await stack.client.get(
            f"{CONTRACTS}/{contract}/versions/1.0.0/meanings", headers=bearer(reader)
        )
        assert by_semver.status_code == 200
        assert by_semver.json()["bindings"] == meanings["bindings"]


async def test_an_unreadable_term_is_not_available_and_names_nothing(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        total, _ = await approved_term(stack, chain.org, "Secret Total", "Hidden meaning.")
        odcs = f"urn:dc:meanings:{uuid.uuid4().hex}"
        contract, draft, etag = await stack.create_contract(
            chain.team, bound_yaml(odcs, "1.0.0", ("total", total, 1))
        )
        assert (await stack.publish(contract, draft, etag)).status_code == 201
        reader, principal = stack.token("meanings-blind")
        stack.grant_sql(principal, "consumer", chain.team)
        state = stack.contracts_app.state
        original = state.authorizer_factory
        state.authorizer_factory = lambda request: GlossaryBlind(original(request))
        try:
            answer = await stack.client.get(
                f"{CONTRACTS}/{contract}/versions/latest/meanings", headers=bearer(reader)
            )
        finally:
            state.authorizer_factory = original
        assert answer.status_code == 200, answer.text
        [binding] = answer.json()["bindings"]
        assert binding["available"] is False
        assert binding["state"] == "approved"
        assert binding["version"] == "1.0"
        for key in ("name", "meaning", "logical_type", "classification"):
            assert binding[key] is None
        assert "Secret" not in answer.text
        assert "Hidden" not in answer.text


async def test_a_binding_outside_the_chain_or_to_an_unknown_term_is_not_found(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other = await stack.chain()
        elsewhere, _ = await approved_term(stack, other.org, "Other Total", "Not in the chain.")
        unknown = str(uuid.uuid4())
        odcs = f"urn:dc:meanings:{uuid.uuid4().hex}"
        body = bound_yaml(odcs, "1.0.0", ("a", elsewhere, 1), ("b", unknown, 2))
        contract, draft, etag = await stack.create_contract(chain.team, body)
        assert (await stack.publish(contract, draft, etag)).status_code == 201
        answer = await stack.client.get(
            f"{CONTRACTS}/{contract}/versions/latest/meanings", headers=bearer(stack.admin_token)
        )
        assert answer.status_code == 200, answer.text
        first, second = answer.json()["bindings"]
        for binding in (first, second):
            assert binding["state"] == "not_found"
            assert binding["available"] is False
            assert binding["version"] is None
            assert binding["recorded"] is True
            assert binding["name"] is None
        assert second["major"] == 2


async def test_a_version_without_index_rows_is_resolved_now_and_flagged(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        total, _ = await approved_term(stack, chain.org, "Order Total", "What it costs.")
        odcs = f"urn:dc:meanings:{uuid.uuid4().hex}"
        contract, draft, etag = await stack.create_contract(
            chain.team, bound_yaml(odcs, "1.0.0", ("total", total, 1))
        )
        assert (await stack.publish(contract, draft, etag)).status_code == 201
        sql(
            stack.contracts_db_url,
            "DELETE FROM contract_term_binding WHERE contract_id = %s RETURNING id",
            contract,
        )
        answer = await stack.client.get(
            f"{CONTRACTS}/{contract}/versions/latest/meanings", headers=bearer(stack.admin_token)
        )
        assert answer.status_code == 200, answer.text
        [binding] = answer.json()["bindings"]
        assert binding["recorded"] is False
        assert binding["version"] == "1.0"
        assert binding["available"] is True
        assert binding["name"] == "Order Total"


async def test_an_unpublished_version_and_an_unreadable_contract_are_404(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        total, _ = await approved_term(stack, chain.org, "Order Total", "What it costs.")
        odcs = f"urn:dc:meanings:{uuid.uuid4().hex}"
        contract, draft, etag = await stack.create_contract(
            chain.team, bound_yaml(odcs, "1.0.0", ("total", total, 1))
        )
        assert (await stack.publish(contract, draft, etag)).status_code == 201
        second = await stack.client.post(
            f"{CONTRACTS}/{contract}/drafts",
            json={"from_version": "1.0.0", "bump": "minor"},
            headers=bearer(stack.admin_token),
        )
        assert second.status_code == 201, second.text
        created = second.json()["draft"]
        publish = await stack.publish(contract, created["id"], created["etag"])
        assert publish.status_code == 201, publish.text
        unpublished = await stack.client.post(
            f"{CONTRACTS}/{contract}/versions/1.1.0/unpublish", headers=bearer(stack.admin_token)
        )
        assert unpublished.status_code == 200, unpublished.text
        reader, principal = stack.token("meanings-consumer")
        stack.grant_sql(principal, "consumer", chain.team)
        gone = await stack.client.get(
            f"{CONTRACTS}/{contract}/versions/1.1.0/meanings", headers=bearer(reader)
        )
        assert gone.status_code == 404
        document = await stack.client.get(
            f"{CONTRACTS}/{contract}/versions/1.1.0", headers=bearer(reader)
        )
        assert document.status_code == 404
        assert gone.json()["type"] == document.json()["type"]
        stranger, _ = stack.token("meanings-stranger")
        hidden = await stack.client.get(
            f"{CONTRACTS}/{contract}/versions/latest/meanings", headers=bearer(stranger)
        )
        unknown = await stack.client.get(
            f"{CONTRACTS}/{uuid.uuid4()}/versions/latest/meanings", headers=bearer(stranger)
        )
        assert hidden.status_code == unknown.status_code == 404
        bad_ref = await stack.client.get(
            f"{CONTRACTS}/{contract}/versions/not-semver/meanings", headers=bearer(reader)
        )
        assert bad_ref.status_code == 404
