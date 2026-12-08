"""Glossary routes on their refusal paths: archived folders, hidden terms, identity doubt.

An archived folder is read-only for every decision on a proposal and for deprecation; an approved
term the caller may not see answers the same 404 as an unknown one; and any doubt of identity
(a failing read check, an authorizer that cannot name the caller's groups) is a 503, never a
guess.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from typing import Any

import httpx
import psycopg
import pytest
from dc_contracts.api import glossary as glossary_api
from dc_contracts.glossary import candidates

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

GLOSSARY = "/api/v1/glossary"


class _NoGrantees:
    """An authorizer that decides and lists folders but cannot name the caller's groups."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def check(self, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.check(*args, **kwargs)

    async def accessible_folders(self, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.accessible_folders(*args, **kwargs)


@contextmanager
def without_grantees(stack: Any) -> Iterator[None]:
    state = stack.contracts_app.state
    original = state.authorizer_factory
    state.authorizer_factory = lambda request: _NoGrantees(original(request))
    try:
        yield
    finally:
        state.authorizer_factory = original


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def term_body(name: str, owner_id: str) -> dict[str, Any]:
    return {
        "name": name,
        "meaning": "The identifier a customer is known by.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }


def assert_problem(response: httpx.Response, status: int, slug: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["type"] == f"urn:dc:problem:{slug}"


async def post(
    stack: Any, path: str, token: str, body: dict[str, Any] | None = None
) -> httpx.Response:
    response: httpx.Response = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(token), **({} if body is None else {"json": body})
    )
    return response


async def test_an_archived_folder_takes_no_decision_on_a_proposal_or_a_term(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        approved = await post(
            stack, f"/folders/{chain.team}/terms", editor, term_body("A", editor_id)
        )
        approved_version = approved.json()["proposal"]["id"]
        done = await post(stack, f"/proposals/{approved_version}/approve", steward)
        assert done.status_code == 200, done.text
        term_id = done.json()["id"]
        pending = await post(
            stack, f"/folders/{chain.team}/terms", editor, term_body("B", editor_id)
        )
        pending_id = pending.json()["proposal"]["id"]
        events = sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"]

        archived = await stack.identity.post(
            f"/api/v1/identity/folders/{chain.project}/archive", headers=bearer(stack.admin_token)
        )
        assert archived.status_code == 200, archived.text

        assert_problem(
            await post(stack, f"/proposals/{pending_id}/approve", steward), 409, "folder-archived"
        )
        assert_problem(
            await post(stack, f"/proposals/{pending_id}/reject", steward, {"reason": "no"}),
            409,
            "folder-archived",
        )
        assert_problem(
            await post(stack, f"/proposals/{pending_id}/withdraw", editor), 409, "folder-archived"
        )
        assert_problem(
            await post(stack, f"/terms/{term_id}/deprecate", steward), 409, "folder-archived"
        )
        state = sql(
            stack.contracts_db_url,
            "SELECT state FROM glossary_term_version WHERE id = %s",
            pending_id,
        )
        assert state == [{"state": "proposed"}]
        assert sql(stack.contracts_db_url, "SELECT count(*) AS n FROM outbox")[0]["n"] == events


async def test_an_approved_term_the_caller_cannot_see_is_an_unknown_one(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        outsider, _ = stack.token("outsider")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        proposed = await post(
            stack, f"/folders/{chain.team}/terms", editor, term_body("A", editor_id)
        )
        version_id = proposed.json()["proposal"]["id"]
        approved = await post(stack, f"/proposals/{version_id}/approve", steward)
        assert approved.status_code == 200, approved.text

        # The version is released, so only the term's visibility decides: hidden is not found.
        assert_problem(
            await post(stack, f"/proposals/{version_id}/withdraw", outsider), 404, "not-found"
        )


async def test_identity_doubt_on_the_read_check_is_a_503(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        admin = stack.admin_token
        with stack.flaky_authz(fail_permissions=frozenset({"glossary:read-approved"})):
            similar = await stack.client.get(
                f"{GLOSSARY}/similar",
                headers=bearer(admin),
                params={"folder_id": chain.team, "name": "customer"},
            )
            matches = await post(
                stack, "/term-matches", admin, {"folder_id": chain.team, "columns": ["customer_id"]}
            )
        assert_problem(similar, 503, "service-unavailable")
        assert_problem(matches, 503, "service-unavailable")


async def test_an_authorizer_that_cannot_name_the_groups_makes_the_personal_lists_503(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        with without_grantees(stack):
            overdue = await stack.client.get(
                f"{GLOSSARY}/overdue", headers=bearer(stack.admin_token)
            )
        assert_problem(overdue, 503, "service-unavailable")


async def test_an_impact_preview_is_503_when_identity_cannot_answer(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        proposed = await post(
            stack, f"/folders/{chain.team}/terms", editor, term_body("A", editor_id)
        )
        version_id = proposed.json()["proposal"]["id"]
        with stack.flaky_authz(fail_permissions=frozenset({"glossary:read"})):
            response = await stack.client.get(
                f"{GLOSSARY}/proposals/{version_id}/impact", headers=bearer(stack.admin_token)
            )
        assert_problem(response, 503, "service-unavailable")


async def test_a_candidate_that_vanishes_after_the_decision_answers_404(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other_team = await stack.team_in_org(chain.org, "other")
        for team, odcs_id, column in (
            (chain.team, "urn:c:gone-a", "customer_email"),
            (other_team, "urn:c:gone-b", "CustomerEmail"),
        ):
            document = (
                f'apiVersion: v3.2.0\nkind: DataContract\nid: {odcs_id}\nversion: "1.0.0"\n'
                "status: active\nname: Customers\nschema:\n  - name: customers\n"
                f"    properties:\n      - name: {column}\n        logicalType: string\n"
            ).encode()
            contract_id, draft_id, etag = await stack.create_contract(team, document)
            published = await stack.publish(contract_id, draft_id, etag)
            assert published.status_code == 201, published.text
        await stack.contracts_app.state.candidate_detector.pass_once()
        page = await stack.client.get(f"{GLOSSARY}/candidates", headers=bearer(stack.admin_token))
        candidate = page.json()["items"][0]["id"]

        async def vanished(*args: Any, **kwargs: Any) -> None:
            return None

        # A prune committed between the decision and the answer: the decision stands.
        monkeypatch.setattr(candidates, "get_candidate", vanished)
        response = await post(
            stack, f"/candidates/{candidate}/dismiss", stack.admin_token, {"reason": "noise"}
        )
        assert_problem(response, 404, "not-found")
        state = sql(
            stack.contracts_db_url, "SELECT state FROM glossary_candidate WHERE id = %s", candidate
        )
        assert state == [{"state": "dismissed"}]


async def test_a_term_purged_after_the_resolver_read_it_is_a_404_not_a_500(
    make_stack: MakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, editor_id = stack.token("editor")
        steward, steward_id = stack.token("steward")
        stack.grant_sql(editor_id, "team_editor", chain.team)
        stack.grant_sql(steward_id, "data_steward", chain.org)
        proposed = await post(
            stack, f"/folders/{chain.team}/terms", editor, term_body("A", editor_id)
        )
        approved = await post(
            stack, f"/proposals/{proposed.json()['proposal']['id']}/approve", steward
        )
        assert approved.status_code == 200, approved.text
        term_id = approved.json()["id"]

        real = glossary_api.current_decision

        def purged_meanwhile(request: Any) -> Any:
            # The route's resolver has already found the term; a concurrent folder purge now
            # commits its delete, before the handler reads the term.
            url = stack.contracts_db_url.replace("postgresql+psycopg://", "postgresql://")
            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute("SET session_replication_role = replica")
                conn.execute("DELETE FROM glossary_term WHERE id = %s", (term_id,))
            return real(request)

        monkeypatch.setattr(glossary_api, "current_decision", purged_meanwhile)
        response = await post(
            stack, f"/terms/{term_id}/change-check", editor, term_body("A", editor_id)
        )
        assert_problem(response, 404, "not-found")
