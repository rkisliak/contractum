"""An ALLOW decision without folder facts is refused as a plain 404 by every folder-bound write.

A route that depends on a folder's facts (archived flag, ancestors) never trusts an answer that
lacks them: it answers the uniform ``not-found`` and writes nothing. The real authorizer always
sends the facts with an ALLOW on a folder target, so the tests wrap it and drop them.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from typing import Any

import httpx
import pytest
from dc_auth.authorizer import Decision

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"
CONTRACTS = "/api/v1/contracts"
UNKNOWN = "019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa"


class _NoFolderFacts:
    """Delegates to the real authorizer but strips the folder facts from every decision."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def check(self, *args: Any, **kwargs: Any) -> Decision:
        decision: Decision = await self._inner.check(*args, **kwargs)
        return decision.model_copy(update={"folder": None})

    # Explicit (not ``__getattr__``): the runtime protocol checks look at the class.
    async def accessible_folders(self, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.accessible_folders(*args, **kwargs)

    async def accessible_folders_with_ancestors(self, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.accessible_folders_with_ancestors(*args, **kwargs)

    async def grantees(self, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.grantees(*args, **kwargs)

    async def check_members(self, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.check_members(*args, **kwargs)


@contextmanager
def without_folder_facts(stack: Any) -> Iterator[None]:
    state = stack.contracts_app.state
    original = state.authorizer_factory
    state.authorizer_factory = lambda request: _NoFolderFacts(original(request))
    try:
        yield
    finally:
        state.authorizer_factory = original


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def assert_not_found(response: httpx.Response) -> None:
    assert response.status_code == 404, response.text
    assert response.json()["type"] == "urn:dc:problem:not-found"


def term_body(owner_id: str) -> dict[str, Any]:
    return {
        "name": "Customer ID",
        "meaning": "The identifier a customer is known by.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }


def document(odcs_id: str, column: str = "customer_email") -> bytes:
    return (
        f'apiVersion: v3.2.0\nkind: DataContract\nid: {odcs_id}\nversion: "1.0.0"\n'
        "status: active\nname: Customers\nschema:\n  - name: customers\n    properties:\n"
        f"      - name: {column}\n        logicalType: string\n"
    ).encode()


async def test_glossary_writes_refuse_a_decision_without_folder_facts(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        admin = stack.admin_token
        editor, editor_id = stack.token("editor")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        created = await stack.client.post(
            f"{GLOSSARY}/folders/{chain.team}/terms",
            json=term_body(editor_id),
            headers=bearer(editor),
        )
        assert created.status_code == 201, created.text
        term_id = created.json()["id"]
        before = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]

        with without_folder_facts(stack):
            assert_not_found(
                await stack.client.post(
                    f"{GLOSSARY}/folders/{chain.team}/terms",
                    json=term_body(editor_id),
                    headers=bearer(editor),
                )
            )
            assert_not_found(
                await stack.client.post(
                    f"{GLOSSARY}/terms/{term_id}/proposals",
                    json=term_body(editor_id),
                    headers=bearer(editor),
                )
            )
            assert_not_found(
                await stack.client.post(
                    f"{GLOSSARY}/folders/{chain.team}/imports",
                    content=b"name\nX\n",
                    headers={**bearer(admin), "Content-Type": "text/csv"},
                    params={"dry_run": "false"},
                )
            )
        after = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]
        assert after == before


async def test_candidate_writes_refuse_a_decision_without_folder_facts(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        admin = stack.admin_token
        other_team = await stack.team_in_org(chain.org, "other")
        for team, odcs_id, column in (
            (chain.team, "urn:c:facts-a", "customer_email"),
            (other_team, "urn:c:facts-b", "CustomerEmail"),
        ):
            contract_id, draft_id, etag = await stack.create_contract(
                team, document(odcs_id, column)
            )
            published = await stack.publish(contract_id, draft_id, etag)
            assert published.status_code == 201, published.text
        await stack.contracts_app.state.candidate_detector.pass_once()
        page = await stack.client.get(f"{GLOSSARY}/candidates", headers=bearer(admin))
        candidate = page.json()["items"][0]["id"]
        before = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]

        with without_folder_facts(stack):
            assert_not_found(
                await stack.client.post(
                    f"{GLOSSARY}/folders/{chain.team}/candidate-sources",
                    content=b"[]",
                    headers={**bearer(admin), "Content-Type": "application/json"},
                    params={"dry_run": "false"},
                )
            )
            assert_not_found(
                await stack.client.patch(
                    f"{GLOSSARY}/candidates/{candidate}",
                    json={"name": "Customer Email"},
                    headers=bearer(admin),
                )
            )
            assert_not_found(
                await stack.client.post(
                    f"{GLOSSARY}/candidates/{candidate}/promote",
                    json={
                        "folder_id": chain.team,
                        "name": "Customer Email",
                        "meaning": "The address a customer receives mail at.",
                        "logical_type": "string",
                        "classification": "internal",
                        "pii": False,
                        "owner": {"type": "user", "id": "fake:owner"},
                    },
                    headers=bearer(admin),
                )
            )
        after = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]
        assert after == before
        state = sql(
            stack.contracts_db_url, "SELECT state FROM glossary_candidate WHERE id = %s", candidate
        )
        assert state == [{"state": "open"}]


async def test_rule_set_attachment_writes_refuse_a_decision_without_folder_facts(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        admin = stack.admin_token
        contract_id, _, _ = await stack.create_contract(chain.team, document("urn:c:attach"))
        rule_set_id = str(uuid.uuid4())
        path = f"{CONTRACTS}/contracts/{contract_id}/rule-sets/{rule_set_id}"

        with without_folder_facts(stack):
            assert_not_found(await stack.client.put(path, headers=bearer(admin)))
            assert_not_found(await stack.client.delete(path, headers=bearer(admin)))
