"""Edge behaviour of the contracts persistence and publish code that no route test reaches.

Each test drives one branch through the public function or the route that owns it: the
repository reads and writes, the template lookups, the pin policy seam, the folder purge guard,
and the publish and save paths that depend on the glossary term resolver.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import pytest
from dc_auth.authorizer import FolderFacts
from dc_auth.principal import Principal, principal_to_actor
from dc_contracts import cards, validation_client
from dc_contracts.api import drafts as drafts_api
from dc_contracts.cards import update_card
from dc_contracts.models import OutboxEvent
from dc_contracts.repo import get_contract_with_version, insert_contract
from dc_contracts.templates import latest_version, locked_template
from dc_contracts.versions import create_draft, read_contract
from dc_core.problems import ProblemError
from dc_core.uow import UnitOfWork
from dc_odcs import TooManyLinks, extract_search_fields, parse_contract
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.integration

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

CONTRACTS = "/api/v1/contracts/contracts"
ACTOR = Principal(
    id="fake:gaps",
    type="user",
    display="gaps",
    issuer="https://issuer.test",
    subject="gaps",
    via="jwt",
    scopes=frozenset({"api"}),
)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def doc(odcs_id: str | None = None) -> bytes:
    ident = odcs_id or f"urn:dc:gaps:{uuid.uuid4().hex}"
    return (
        f'apiVersion: v3.2.0\nkind: DataContract\nid: {ident}\nversion: "1.0.0"\n'
        "status: active\nname: Orders\n"
        "schema:\n  - name: orders\n    properties:\n      - name: id\n"
        "        logicalType: string\n"
    ).encode()


@asynccontextmanager
async def unit(stack: Any) -> AsyncIterator[UnitOfWork]:
    async with UnitOfWork(
        stack.contracts_app.state.session_factory,
        actor=principal_to_actor(ACTOR),
        outbox_model=OutboxEvent,
        service="contracts",
    ) as uow:
        yield uow


# --- repo ----------------------------------------------------------------------------------------


async def test_an_unknown_contract_has_no_head_row(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        async with stack.contracts_app.state.session_factory() as session:
            assert await get_contract_with_version(session, uuid.uuid4()) is None


async def test_an_insert_that_breaks_another_constraint_than_the_odcs_id_is_raised_unmapped(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        team = uuid.UUID(chain.team)
        facts = FolderFacts(
            id=team,
            kind="team",
            slug="team",
            path="team",
            ancestor_ids=(uuid.UUID(chain.org), uuid.UUID(chain.project), team),
            organization_id=uuid.UUID(chain.org),
            archived=False,
        )
        parsed = parse_contract(doc(), "application/yaml")
        fields = extract_search_fields(parsed.document)
        raw = doc()
        no_template = uuid.uuid4()  # names no template version: the origin FK refuses
        async with unit(stack) as uow:
            with pytest.raises(IntegrityError) as caught:
                await insert_contract(
                    uow,
                    facts,
                    parsed,
                    fields,
                    raw=raw,
                    template_id=no_template,
                    template_version=1,
                )
        assert "fk_contract_template_origin" in str(caught.value.orig.diag.constraint_name)  # type: ignore[union-attr]


# --- templates -----------------------------------------------------------------------------------


async def test_an_unknown_template_is_a_404_and_has_no_version(make_stack: MakeStack) -> None:
    async with make_stack() as stack:
        async with stack.contracts_app.state.session_factory() as session:
            with pytest.raises(ProblemError) as caught:
                await locked_template(session, uuid.uuid4())
            assert (caught.value.status, caught.value.slug) == (404, "not-found")
            for include_deprecated in (True, False):
                assert (
                    await latest_version(
                        session, uuid.uuid4(), include_deprecated=include_deprecated
                    )
                    is None
                )


# --- versions ------------------------------------------------------------------------------------


async def test_an_unknown_contract_is_a_404_for_a_read_and_for_a_new_draft(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        async with stack.contracts_app.state.session_factory() as session:
            with pytest.raises(ProblemError) as read:
                await read_contract(session, uuid.uuid4())
        assert (read.value.status, read.value.slug) == (404, "not-found")
        async with unit(stack) as uow:
            with pytest.raises(ProblemError) as created:
                await create_draft(
                    uow,
                    uuid.uuid4(),
                    from_version="1.0.0",
                    from_draft_id=None,
                    bump_kind="minor",
                    settings=stack.contracts_app.state.settings,
                )
        assert (created.value.status, created.value.slug) == (404, "not-found")


async def test_a_term_resolver_over_the_link_cap_is_422_too_many_links(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        contract, draft, etag = await stack.create_contract(chain.team, doc())

        def over_the_cap(*_args: Any) -> Any:
            async def _resolve(_session: Any) -> Any:
                raise TooManyLinks(kind="term", limit=1)

            return _resolve

        monkeypatch.setattr(drafts_api, "draft_term_resolver", over_the_cap)
        refused = await stack.publish(contract, draft, etag)
        assert refused.status_code == 422, refused.text
        assert refused.json()["type"] == "urn:dc:problem:too-many-links"
        state = sql(
            stack.contracts_db_url, "SELECT state FROM contract_version WHERE id = %s", draft
        )
        assert state == [{"state": "draft"}]


async def test_a_publish_without_a_term_resolver_publishes_and_indexes_no_bindings(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        contract, draft, etag = await stack.create_contract(chain.team, doc())
        monkeypatch.setattr(drafts_api, "draft_term_resolver", lambda *_args: None)
        published = await stack.publish(contract, draft, etag)
        assert published.status_code == 201, published.text
        bindings = sql(
            stack.contracts_db_url,
            "SELECT count(*) AS n FROM contract_term_binding WHERE version_id = %s",
            draft,
        )
        assert bindings == [{"n": 0}]


async def test_a_draft_save_still_succeeds_when_the_term_facts_cannot_be_read(
    make_stack: MakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        calls: list[int] = []

        def broken(*_args: Any) -> Any:
            async def _resolve(_session: Any) -> Any:
                calls.append(1)
                raise RuntimeError("glossary tables unreadable")

            return _resolve

        monkeypatch.setattr(validation_client, "draft_term_resolver", broken)
        contract, _draft, _etag = await stack.create_contract(chain.team, doc())
        assert calls  # the advisory save-mode run asked for the facts and went on without them
        read = await stack.client.get(f"{CONTRACTS}/{contract}", headers=bearer(stack.admin_token))
        assert read.status_code == 200, read.text


# --- subscriptions -------------------------------------------------------------------------------


async def test_a_contract_that_does_not_accept_pins_refuses_a_pin_with_403(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        contract, _ = await stack.publish_versions(chain.team, ["1.0.0"])
        card = await stack.create_card(chain.team)
        # Only the ``open`` policy exists (the seam is switched off by a check constraint); lift the
        # check in this test database to exercise the policy test itself.
        [constraint] = sql(
            stack.contracts_db_url,
            "SELECT conname FROM pg_constraint WHERE conrelid = 'contract'::regclass"
            " AND conname LIKE '%%subscription_policy_known'",
        )
        sql(
            stack.contracts_db_url,
            f'ALTER TABLE contract DROP CONSTRAINT "{constraint["conname"]}"',
        )
        sql(
            stack.contracts_db_url,
            "UPDATE contract SET subscription_policy = 'closed' WHERE id = %s",
            contract,
        )
        refused = await stack.subscribe(card["id"], contract, "1.0.0")
        assert refused.status_code == 403, refused.text
        assert refused.json()["type"] == "urn:dc:problem:forbidden"


# --- folder purge --------------------------------------------------------------------------------


async def test_a_purge_refuses_a_deleted_contract_that_is_still_pinned(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other_team = await stack.team_in_org(chain.org, "other")
        contract, _ = await stack.publish_versions(chain.team, ["1.0.0"])
        card = await stack.create_card(other_team)
        pinned = await stack.subscribe(card["id"], contract, "1.0.0")
        assert pinned.status_code == 201, pinned.text
        # The delete guard refuses a pinned contract, so the state is made in the database.
        sql(
            stack.contracts_db_url,
            "UPDATE contract SET deleted_at = now(), deleted_by = 'fake:gaps' WHERE id = %s",
            contract,
        )
        refused = await stack.client.post(
            f"/internal/v1/contracts/folders/{chain.team}/purge",
            headers=bearer(stack.admin_token),
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["type"] == "urn:dc:problem:conflict"
        remaining = sql(
            stack.contracts_db_url,
            "SELECT count(*) AS n FROM contract WHERE id = %s",
            contract,
        )
        assert remaining == [{"n": 1}]


# --- cards ---------------------------------------------------------------------------------------


async def test_a_card_update_without_a_host_policy_still_checks_the_resolved_host(
    make_stack: MakeStack, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        created = await stack.create_card(chain.team)
        resolved: list[str] = []

        async def resolves(host: str, _port: int, _settings: Any) -> list[str]:
            resolved.append(host)
            return ["93.184.216.34"]

        monkeypatch.setattr(cards, "check_resolved_host", resolves)
        async with unit(stack) as uow:
            card, changed, _secret = await update_card(
                uow,
                uuid.UUID(created["id"]),
                {"webhook_url": "https://hooks.example.test/hook"},
                settings=stack.contracts_app.state.settings,
            )
            assert changed
            assert card.webhook_url == "https://hooks.example.test/hook"
            await uow.commit()
        assert resolved == ["hooks.example.test"]
        [row] = sql(
            stack.contracts_db_url,
            "SELECT webhook_url FROM subscriber_card WHERE id = %s",
            created["id"],
        )
        assert row["webhook_url"] == "https://hooks.example.test/hook"
