"""Folder usage, purge and the whole folder delete across identity, contracts and validation.

Quick 261119-0v1. The stack runs the real identity, validation and contracts apps; identity's
folder-usage port is wired to the other two apps in-process (``HttpFolderUsage`` over ASGI), so a
``DELETE /folders/{id}`` through identity exercises the real internal usage and purge routes, the
immutability-trigger bypass and the audit events.

Glossary terms take part too: a proposed, approved or deprecated term blocks the delete, and a
term that was only ever rejected or withdrawn goes with the folder, with its versions, search keys
and notice dismissals. An Organization's abbreviation list never blocks and goes with the
Organization folder; another Organization's list stays.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from dc_contracts.glossary.abbreviations import hold_organization_list
from dc_contracts.glossary.keys import organization_terms
from dc_contracts.glossary.models import GlossaryTerm
from dc_identity.folder_usage import HttpFolderUsage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

MakeStack = Callable[..., AbstractAsyncContextManager[Any]]
Sql = Callable[..., list[dict[str, Any]]]

CONTRACTS = "/api/v1/contracts/contracts"
GLOSSARY = "/api/v1/glossary"
FIXTURES = Path(__file__).resolve().parents[3] / "shared" / "dc-odcs" / "tests" / "fixtures"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def doc(odcs_id: str, *, version: str = "1.0.0") -> bytes:
    return (
        f'apiVersion: v3.2.0\nkind: DataContract\nid: {odcs_id}\nversion: "{version}"\n'
        "status: draft\nname: Orders\n"
        "schema:\n  - name: orders\n    properties:\n      - name: id\n"
        "        logicalType: string\n"
    ).encode()


def usage_url(folder: str) -> str:
    return f"/internal/v1/contracts/folders/{folder}/usage"


def purge_url(folder: str) -> str:
    return f"/internal/v1/contracts/folders/{folder}/purge"


def wire_identity(stack: Any) -> None:
    """Point identity's folder-usage port at the in-process contracts and validation apps."""
    contracts = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=stack.contracts_app), base_url="http://contracts"
    )
    validation = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=stack.validation_app), base_url="http://validation"
    )
    stack.identity_app.state.folder_usage = HttpFolderUsage(contracts, validation, timeout_s=10.0)


async def published(stack: Any, team: str, *, version: str = "1.0.0") -> tuple[str, str]:
    odcs_id = f"folderusage-{uuid.uuid4().hex}"
    contract, draft, etag = await stack.create_contract(team, doc(odcs_id, version=version))
    assert (await stack.publish(contract, draft, etag)).status_code == 201
    return contract, odcs_id


async def soft_delete(stack: Any, contract: str) -> None:
    resp = await stack.client.delete(f"{CONTRACTS}/{contract}", headers=bearer(stack.admin_token))
    assert resp.status_code == 204, resp.text


async def create_template(stack: Any, folder: str) -> str:
    resp = await stack.client.post(
        f"/api/v1/contracts/folders/{folder}/templates",
        params={"name": f"tpl-{uuid.uuid4().hex[:6]}"},
        content=(FIXTURES / "valid-v3.2.0.yaml").read_bytes(),
        headers={**bearer(stack.admin_token), "Content-Type": "application/yaml"},
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["template"]["id"])


async def archive_card(stack: Any, card: str) -> None:
    resp = await stack.client.post(
        f"/api/v1/contracts/cards/{card}/archive", headers=bearer(stack.admin_token)
    )
    assert resp.status_code == 200, resp.text


def term_body(name: str, owner_id: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "meaning": f"What {name} means for the folder delete.",
        "synonyms": [f"{name} alias"],
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": {"type": "user", "id": owner_id},
    }
    body.update(overrides)
    return body


async def glossary_post(
    stack: Any, path: str, token: str, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    resp = await stack.client.post(
        f"{GLOSSARY}{path}", headers=bearer(token), **({} if body is None else {"json": body})
    )
    assert resp.status_code in (200, 201), resp.text
    answer: dict[str, Any] = resp.json()
    return answer


class Glossary:
    """An editor who proposes in the given Teams and a steward who decides in their Organization."""

    def __init__(self, stack: Any, chain: Any, *teams: str) -> None:
        self.stack = stack
        self.editor, self.editor_id = stack.token(f"editor-{uuid.uuid4().hex[:8]}")
        self.steward, steward_id = stack.token(f"steward-{uuid.uuid4().hex[:8]}")
        for team in (chain.team, *teams):
            stack.grant_sql(self.editor_id, "team_editor", team)
        stack.grant_sql(steward_id, "data_steward", chain.org)

    async def propose(self, folder: str, name: str) -> dict[str, Any]:
        body = term_body(name, self.editor_id)
        return await glossary_post(self.stack, f"/folders/{folder}/terms", self.editor, body)

    async def approve(self, folder: str, name: str) -> dict[str, Any]:
        term = await self.propose(folder, name)
        return await glossary_post(
            self.stack, f"/proposals/{term['proposal']['id']}/approve", self.steward
        )

    async def deprecate(self, folder: str, name: str) -> dict[str, Any]:
        term = await self.approve(folder, name)
        return await glossary_post(self.stack, f"/terms/{term['id']}/deprecate", self.steward)

    async def reject(self, folder: str, name: str) -> dict[str, Any]:
        term = await self.propose(folder, name)
        return await glossary_post(
            self.stack,
            f"/proposals/{term['proposal']['id']}/reject",
            self.steward,
            {"reason": "Not a term of this folder."},
        )

    async def rejected_then_withdrawn(self, folder: str, name: str) -> tuple[str, list[str]]:
        """A term rejected once, proposed again and withdrawn: two never-approved versions.

        The proposer dismisses the rejection notice, so the purge has a dismissal to remove.
        """
        term = await self.propose(folder, name)
        first = term["proposal"]["id"]
        await glossary_post(
            self.stack, f"/proposals/{first}/reject", self.steward, {"reason": "Say it plainer."}
        )
        await glossary_post(self.stack, f"/notices/{first}/dismiss", self.editor)
        again = await glossary_post(
            self.stack,
            f"/terms/{term['id']}/proposals",
            self.editor,
            term_body(f"{name} again", self.editor_id),
        )
        second = again["proposal"]["id"]
        await glossary_post(self.stack, f"/proposals/{second}/withdraw", self.editor)
        return str(term["id"]), [first, second]


def count(stack: Any, sql: Sql, table: str, where: str = "true", *params: object) -> int:
    query = f"SELECT count(*) AS n FROM {table} WHERE {where}"  # noqa: S608 - test-only literals
    rows = sql(stack.contracts_db_url, query, *params)
    return int(rows[0]["n"])


async def test_usage_counts_live_things_as_blockers_and_leftovers_as_purges(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        empty = await stack.client.get(usage_url(chain.team), headers=bearer(stack.admin_token))
        assert empty.status_code == 200, empty.text
        assert empty.json() == {
            "folder_id": chain.team,
            "contracts": 0,
            "templates": 0,
            "subscriber_cards": 0,
            "glossary_terms": 0,
            "deleted_contracts": 0,
            "archived_subscriber_cards": 0,
            "glossary_terms_withdrawn": 0,
            "glossary_abbreviations": 0,
        }

        await published(stack, chain.team)
        gone, _ = await published(stack, chain.team)
        await soft_delete(stack, gone)
        draft_only, _draft, _etag = await stack.create_contract(
            chain.team, doc(f"folderusage-{uuid.uuid4().hex}")
        )
        assert draft_only  # a contract with only a draft is live too
        await create_template(stack, chain.team)
        await stack.create_card(chain.team)
        retired = await stack.create_card(chain.team)
        await archive_card(stack, retired["id"])

        got = await stack.client.get(usage_url(chain.team), headers=bearer(stack.admin_token))
        assert got.status_code == 200, got.text
        assert got.json() == {
            "folder_id": chain.team,
            "contracts": 2,
            "templates": 1,
            "subscriber_cards": 1,
            "glossary_terms": 0,
            "deleted_contracts": 1,
            "archived_subscriber_cards": 1,
            "glossary_terms_withdrawn": 0,
            "glossary_abbreviations": 0,
        }


async def test_usage_counts_contracts_at_organization_project_and_root_folders(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        for folder in (chain.org, chain.project, stack.root_id):
            before = await stack.client.get(usage_url(folder), headers=bearer(stack.admin_token))
            assert before.status_code == 200, before.text
            base = before.json()["contracts"]
            await published(stack, folder)
            gone, _ = await published(stack, folder)
            await soft_delete(stack, gone)
            got = await stack.client.get(usage_url(folder), headers=bearer(stack.admin_token))
            assert got.status_code == 200, got.text
            body = got.json()
            assert body["contracts"] == base + 1, (folder, body)
            assert body["deleted_contracts"] >= 1, (folder, body)


async def test_usage_counts_live_cards_at_organization_and_project_folders(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        for folder in (chain.org, chain.project):
            await stack.create_card(folder)
            retired = await stack.create_card(folder)
            await archive_card(stack, retired["id"])
            got = await stack.client.get(usage_url(folder), headers=bearer(stack.admin_token))
            assert got.status_code == 200, got.text
            body = got.json()
            assert body["subscriber_cards"] == 1, (folder, body)
            assert body["archived_subscriber_cards"] == 1, (folder, body)


async def test_the_internal_routes_need_folder_delete_with_the_forwarded_bearer(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        editor, principal = stack.token("editor")
        stack.grant_sql(principal, "team_editor", chain.team)
        stranger, _ = stack.token("stranger")
        for url, method in ((usage_url(chain.team), "GET"), (purge_url(chain.team), "POST")):
            anonymous = await stack.client.request(method, url)
            assert anonymous.status_code == 401
            # An editor reads the team but lacks folder:delete.
            forbidden = await stack.client.request(method, url, headers=bearer(editor))
            assert forbidden.status_code == 403
            # No grant at all: the folder is invisible.
            unknown = await stack.client.request(method, url, headers=bearer(stranger))
            assert unknown.status_code == 404


async def test_purge_refuses_while_a_blocker_is_left_and_removes_nothing(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        live, _ = await published(stack, chain.team)
        gone, _ = await published(stack, chain.team)
        await soft_delete(stack, gone)
        refused = await stack.client.post(purge_url(chain.team), headers=bearer(stack.admin_token))
        assert refused.status_code == 409, refused.text
        assert refused.json()["type"] == "urn:dc:problem:folder-not-empty"
        assert refused.json()["blockers"] == [{"kind": "contracts", "count": 1}]
        assert count(stack, sql, "contract", "id = %s", gone) == 1
        assert count(stack, sql, "contract", "id = %s", live) == 1


async def test_deleting_a_folder_purges_its_leftovers_and_only_its_leftovers(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        wire_identity(stack)
        chain = await stack.chain()
        other_team = await stack.team_in_org(chain.org, "other")
        team = chain.team
        admin = bearer(stack.admin_token)

        # In the folder: a live contract (blocks first), then soft-deleted contracts with versions
        # and a draft, an archived card whose pin ended, an unused rule set.
        live, _ = await published(stack, team)
        gone, _ = await published(stack, team)
        extra = await stack.client.post(
            f"{CONTRACTS}/{gone}/drafts",
            json={"from_version": "1.0.0", "bump": "minor"},
            headers=admin,
        )
        assert extra.status_code == 201, extra.text
        # Elsewhere: a contract copied from ``gone`` and a card in another folder whose pin on
        # ``gone`` has ended, and a contract the archived card pinned.
        copy = await stack.client.post(
            f"/api/v1/contracts/folders/{other_team}/contracts/from-version",
            json={
                "source_contract_id": gone,
                "source_version": "1.0.0",
                "odcs_id": f"folderusage-copy-{uuid.uuid4().hex}",
            },
            headers=admin,
        )
        assert copy.status_code == 201, copy.text
        copy_id = copy.json()["contract"]["id"]
        kept, _ = await published(stack, other_team)
        outside_card = await stack.create_card(other_team)
        pin = await stack.subscribe(outside_card["id"], gone, "1.0.0")
        assert pin.status_code == 201, pin.text
        unpinned = await stack.client.post(
            f"/api/v1/contracts/cards/{outside_card['id']}/subscriptions/{pin.json()['id']}"
            "/unsubscribe",
            json={},
            headers=admin,
        )
        assert unpinned.status_code == 200, unpinned.text
        await soft_delete(stack, gone)
        gone2, _ = await published(stack, team)
        await soft_delete(stack, gone2)
        card = await stack.create_card(team)
        assert (await stack.subscribe(card["id"], kept, "1.0.0")).status_code == 201
        await archive_card(stack, card["id"])
        pm = stack.policy_manager(team)
        unused = await stack.new_rule_set(
            team, pm, {"unique-property-names": stack.rule_body()}, name="Unused set"
        )

        # Live contract: 409 and nothing is purged.
        refused = await stack.identity.delete(f"/api/v1/identity/folders/{team}", headers=admin)
        assert refused.status_code == 409, refused.text
        assert refused.json()["blockers"] == [{"kind": "contracts", "count": 1}]
        assert count(stack, sql, "contract", "folder_id = %s", team) == 3
        assert sql(stack.validation_db_url, "SELECT count(*) AS n FROM rule_set")[0]["n"] == 1

        # The check lists what would go with the folder once the live contract is deleted.
        await soft_delete(stack, live)
        check = await stack.identity.get(
            f"/api/v1/identity/folders/{team}/deletion-check", headers=admin
        )
        assert check.status_code == 200, check.text
        assert check.json()["deletable"] is True
        assert check.json()["purges"] == [
            {"kind": "deleted_contracts", "count": 3},
            {"kind": "archived_subscriber_cards", "count": 1},
            {"kind": "unused_rule_sets", "count": 1},
        ]
        before_versions = count(stack, sql, "contract_version")

        deleted = await stack.identity.delete(f"/api/v1/identity/folders/{team}", headers=admin)
        assert deleted.status_code == 204, deleted.text

        # Everything of the folder is gone, in the right dependency order, in both services.
        assert count(stack, sql, "contract", "folder_id = %s", team) == 0
        assert count(stack, sql, "subscriber_card", "folder_id = %s", team) == 0
        assert count(stack, sql, "contract_version", "contract_id IN (%s, %s)", live, gone) == 0
        assert count(stack, sql, "card_subscription", "contract_id = %s", gone) == 0
        assert count(stack, sql, "card_subscription", "card_id = %s", card["id"]) == 0
        assert count(stack, sql, "contract_version") < before_versions
        assert sql(stack.validation_db_url, "SELECT count(*) AS n FROM rule_set")[0]["n"] == 0
        assert (
            sql(stack.validation_db_url, "SELECT count(*) AS n FROM rule_set_version")[0]["n"] == 0
        )
        assert unused  # the id existed
        # Other folders keep their rows; the copy lost only its provenance link.
        assert count(stack, sql, "contract", "id = %s", kept) == 1
        assert count(stack, sql, "contract_version", "contract_id = %s", kept) == 1
        copied = sql(
            stack.contracts_db_url,
            "SELECT origin_contract_id, origin_version_id FROM contract WHERE id = %s",
            copy_id,
        )[0]
        assert copied == {"origin_contract_id": None, "origin_version_id": None}
        # The outside card's ended pin on the purged contract was history of that contract.
        assert count(stack, sql, "subscriber_card", "id = %s", outside_card["id"]) == 1
        # The folder itself is gone from identity and one event per service recorded the counts.
        assert (
            await stack.identity.get(f"/api/v1/identity/folders/{team}", headers=admin)
        ).status_code == 404
        contracts_event = sql(
            stack.contracts_db_url,
            "SELECT after FROM outbox WHERE action = 'folder.purged' AND aggregate_id = %s",
            team,
        )
        assert len(contracts_event) == 1
        assert contracts_event[0]["after"]["deleted_contracts"] == 3
        assert contracts_event[0]["after"]["archived_subscriber_cards"] == 1
        assert contracts_event[0]["after"]["origin_cleared"] == 1
        validation_event = sql(
            stack.validation_db_url,
            "SELECT after FROM outbox WHERE action = 'folder.purged' AND aggregate_id = %s",
            team,
        )
        assert len(validation_event) == 1
        assert validation_event[0]["after"]["rule_sets"] == 1
        identity_event = sql(
            stack.identity_db_url,
            "SELECT before FROM outbox WHERE action = 'folder.deleted' AND aggregate_id = %s",
            team,
        )
        assert len(identity_event) == 1
        assert identity_event[0]["before"]["purged"]["deleted_contracts"] == 3

        # Creating anything in the deleted folder now fails: it no longer resolves.
        again = await stack.post(team, doc(f"folderusage-{uuid.uuid4().hex}"))
        assert again.status_code == 404


async def test_a_mandatory_rule_set_blocks_the_delete_and_nothing_is_purged(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        wire_identity(stack)
        chain = await stack.chain()
        gone, _ = await published(stack, chain.team)
        await soft_delete(stack, gone)
        await stack.mandatory_rule_set(chain.team, enforce=False)
        refused = await stack.identity.delete(
            f"/api/v1/identity/folders/{chain.team}", headers=bearer(stack.admin_token)
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["blockers"] == [{"kind": "rule_sets", "count": 1}]
        # Blocked before the purge: the soft-deleted contract is still there.
        assert count(stack, sql, "contract", "id = %s", gone) == 1
        assert sql(stack.validation_db_url, "SELECT count(*) AS n FROM rule_set")[0]["n"] == 1


async def test_an_outage_of_validation_is_503_and_the_folder_stays(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        wire_identity(stack)
        chain = await stack.chain()
        gone, _ = await published(stack, chain.team)
        await soft_delete(stack, gone)
        stack.identity_app.state.folder_usage = HttpFolderUsage(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=stack.contracts_app), base_url="http://contracts"
            ),
            httpx.AsyncClient(transport=httpx.MockTransport(_refuse), base_url="http://validation"),
            timeout_s=5.0,
        )
        resp = await stack.identity.delete(
            f"/api/v1/identity/folders/{chain.team}", headers=bearer(stack.admin_token)
        )
        assert resp.status_code == 503, resp.text
        assert count(stack, sql, "contract", "id = %s", gone) == 1
        assert (
            await stack.identity.get(
                f"/api/v1/identity/folders/{chain.team}", headers=bearer(stack.admin_token)
            )
        ).status_code == 200


def _refuse(request: httpx.Request) -> httpx.Response:
    return httpx.Response(500)


async def test_the_purge_bypass_never_reaches_live_contracts_or_active_pins(
    make_stack: MakeStack, sql: Sql
) -> None:
    """With the purge setting on, the triggers still refuse live rows and active pins."""
    async with make_stack() as stack:
        chain = await stack.chain()
        live, _ = await published(stack, chain.team)
        card = await stack.create_card(chain.team)
        pin = await stack.subscribe(card["id"], live, "1.0.0")
        assert pin.status_code == 201, pin.text
        gone, _ = await published(stack, chain.team)
        await soft_delete(stack, gone)
        url = stack.contracts_db_url.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(url, autocommit=True) as conn:
            # Without the setting even a deleted contract's versions stay.
            with pytest.raises(psycopg.errors.RaiseException):
                conn.execute("DELETE FROM contract_version WHERE contract_id = %s", (gone,))
            for statement, params in (
                ("DELETE FROM contract_version WHERE contract_id = %s", (live,)),
                ("DELETE FROM card_subscription WHERE id = %s", (pin.json()["id"],)),
            ):
                with conn.transaction():
                    conn.execute("SELECT set_config('dc.folder_purge', 'on', true)")
                    with pytest.raises(psycopg.errors.RaiseException):
                        conn.execute(statement, params)  # type: ignore[arg-type]
        assert count(stack, sql, "contract_version", "contract_id = %s", live) == 1
        assert count(stack, sql, "card_subscription", "id = %s", pin.json()["id"]) == 1


async def test_usage_counts_live_glossary_terms_as_blockers_per_folder(
    make_stack: MakeStack,
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        glossary = Glossary(stack, chain)
        await glossary.propose(chain.team, "Pending ID")
        await glossary.approve(chain.team, "Approved ID")
        await glossary.deprecate(chain.team, "Retired ID")
        await glossary.reject(chain.team, "Rejected ID")
        await glossary.rejected_then_withdrawn(chain.team, "Withdrawn ID")

        got = await stack.client.get(usage_url(chain.team), headers=bearer(stack.admin_token))
        assert got.status_code == 200, got.text
        body = got.json()
        assert (body["glossary_terms"], body["glossary_terms_withdrawn"]) == (3, 2), body
        # Usage is per folder: the Project and Organization above count none of the Team's terms.
        for folder in (chain.project, chain.org):
            above = await stack.client.get(usage_url(folder), headers=bearer(stack.admin_token))
            assert above.status_code == 200, above.text
            assert (above.json()["glossary_terms"], above.json()["glossary_terms_withdrawn"]) == (
                0,
                0,
            )


async def test_a_live_glossary_term_blocks_the_purge_and_nothing_is_removed(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        glossary = Glossary(stack, chain)
        term_id, _versions = await glossary.rejected_then_withdrawn(chain.team, "Leftover ID")
        await glossary.approve(chain.team, "Live ID")
        gone, _ = await published(stack, chain.team)
        await soft_delete(stack, gone)

        refused = await stack.client.post(purge_url(chain.team), headers=bearer(stack.admin_token))
        assert refused.status_code == 409, refused.text
        assert refused.json()["type"] == "urn:dc:problem:folder-not-empty"
        assert refused.json()["blockers"] == [{"kind": "glossary_terms", "count": 1}]
        assert count(stack, sql, "glossary_term", "folder_id = %s", chain.team) == 2
        assert count(stack, sql, "glossary_term", "id = %s", term_id) == 1
        assert count(stack, sql, "contract", "id = %s", gone) == 1


async def test_the_purge_removes_never_approved_terms_and_only_those(
    make_stack: MakeStack, sql: Sql
) -> None:
    async with make_stack() as stack:
        chain = await stack.chain()
        other_team = await stack.team_in_org(chain.org, "other")
        glossary = Glossary(stack, chain, other_team)
        withdrawn, versions = await glossary.rejected_then_withdrawn(chain.team, "Leftover ID")
        rejected = (await glossary.reject(chain.team, "Rejected ID"))["id"]
        # Another folder's terms stay, the approved one and the never-approved one alike.
        kept = (await glossary.approve(other_team, "Kept ID"))["id"]
        kept_withdrawn, _ = await glossary.rejected_then_withdrawn(other_team, "Kept Leftover")
        assert count(stack, sql, "glossary_notice_dismissal", "version_id = %s", versions[0]) == 1
        assert count(stack, sql, "glossary_term_key", "term_id = %s", withdrawn) >= 1

        purged = await stack.client.post(purge_url(chain.team), headers=bearer(stack.admin_token))
        assert purged.status_code == 200, purged.text
        assert purged.json() == {
            "folder_id": chain.team,
            "deleted_contracts": 0,
            "contract_versions": 0,
            "archived_subscriber_cards": 0,
            "card_subscriptions": 0,
            "origin_cleared": 0,
            "glossary_terms_withdrawn": 2,
            "glossary_abbreviations": 0,
        }
        for term in (withdrawn, rejected):
            assert count(stack, sql, "glossary_term", "id = %s", term) == 0
            assert count(stack, sql, "glossary_term_version", "term_id = %s", term) == 0
            assert count(stack, sql, "glossary_term_key", "term_id = %s", term) == 0
        assert count(stack, sql, "glossary_notice_dismissal", "version_id = %s", versions[0]) == 0
        for term in (kept, kept_withdrawn):
            assert count(stack, sql, "glossary_term", "id = %s", term) == 1
            assert count(stack, sql, "glossary_term_version", "term_id = %s", term) >= 1
        event = sql(
            stack.contracts_db_url,
            "SELECT after FROM outbox WHERE action = 'folder.purged' AND aggregate_id = %s",
            chain.team,
        )
        assert len(event) == 1
        assert event[0]["after"]["glossary_terms_withdrawn"] == 2

        # Idempotent: a second purge finds nothing.
        again = await stack.client.post(purge_url(chain.team), headers=bearer(stack.admin_token))
        assert again.status_code == 200, again.text
        assert again.json()["glossary_terms_withdrawn"] == 0


async def test_the_purge_bypass_never_reaches_an_approved_term(
    make_stack: MakeStack, sql: Sql
) -> None:
    """With the purge setting on, the triggers still refuse a term that was ever approved."""
    async with make_stack() as stack:
        chain = await stack.chain()
        glossary = Glossary(stack, chain)
        approved = await glossary.approve(chain.team, "Approved ID")
        change = await glossary_post(
            stack,
            f"/terms/{approved['id']}/proposals",
            glossary.editor,
            term_body("Approved ID", glossary.editor_id, unit="k"),
        )
        await glossary_post(
            stack,
            f"/proposals/{change['proposal']['id']}/reject",
            glossary.steward,
            {"reason": "Keep the unit."},
        )
        deprecated = await glossary.deprecate(chain.team, "Retired ID")
        url = stack.contracts_db_url.replace("postgresql+psycopg://", "postgresql://")
        statements = (
            # Even the rejected change of an approved term stays.
            (
                "DELETE FROM glossary_term_version WHERE state = 'rejected' AND term_id = %s",
                approved,
            ),
            ("DELETE FROM glossary_term_version WHERE term_id = %s", approved),
            ("DELETE FROM glossary_term WHERE id = %s", approved),
            ("DELETE FROM glossary_term_version WHERE term_id = %s", deprecated),
            ("DELETE FROM glossary_term WHERE id = %s", deprecated),
        )
        with psycopg.connect(url, autocommit=True) as conn:
            for statement, term in statements:
                with conn.transaction():
                    conn.execute("SELECT set_config('dc.folder_purge', 'on', true)")
                    with pytest.raises(psycopg.errors.RaiseException):
                        conn.execute(statement, (term["id"],))
        assert count(stack, sql, "glossary_term", "folder_id = %s", chain.team) == 2
        assert count(stack, sql, "glossary_term_version", "term_id = %s", approved["id"]) == 2
        assert count(stack, sql, "glossary_term_version", "term_id = %s", deprecated["id"]) == 1


async def test_identity_refuses_a_folder_with_live_terms_and_purges_never_approved_ones(
    make_stack: MakeStack, sql: Sql
) -> None:
    """The whole delete through identity against the real contracts usage and purge routes."""
    async with make_stack() as stack:
        wire_identity(stack)
        chain = await stack.chain()
        glossary = Glossary(stack, chain)
        admin = bearer(stack.admin_token)
        withdrawn, _versions = await glossary.rejected_then_withdrawn(chain.team, "Leftover ID")
        live = await glossary.propose(chain.team, "Pending ID")

        refused = await stack.identity.delete(
            f"/api/v1/identity/folders/{chain.team}", headers=admin
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["type"] == "urn:dc:problem:folder-not-empty"
        assert refused.json()["blockers"] == [{"kind": "glossary_terms", "count": 1}]
        assert count(stack, sql, "glossary_term", "id = %s", withdrawn) == 1

        # The pending proposal is withdrawn: now no term in the folder was ever approved.
        await glossary_post(stack, f"/proposals/{live['proposal']['id']}/withdraw", glossary.editor)
        check = await stack.identity.get(
            f"/api/v1/identity/folders/{chain.team}/deletion-check", headers=admin
        )
        assert check.status_code == 200, check.text
        assert check.json()["deletable"] is True
        assert check.json()["purges"] == [{"kind": "glossary_terms_withdrawn", "count": 2}]

        deleted = await stack.identity.delete(
            f"/api/v1/identity/folders/{chain.team}", headers=admin
        )
        assert deleted.status_code == 204, deleted.text
        assert count(stack, sql, "glossary_term", "folder_id = %s", chain.team) == 0
        assert count(stack, sql, "glossary_term_version", "term_id = %s", withdrawn) == 0
        identity_event = sql(
            stack.identity_db_url,
            "SELECT before FROM outbox WHERE action = 'folder.deleted' AND aggregate_id = %s",
            chain.team,
        )
        assert len(identity_event) == 1
        assert identity_event[0]["before"]["purged"]["glossary_terms_withdrawn"] == 2


async def add_abbreviation(stack: Any, org: str, abbr: str, expansion: str) -> None:
    resp = await stack.client.post(
        f"{GLOSSARY}/organizations/{org}/abbreviations",
        headers=bearer(stack.admin_token),
        json={"abbr": abbr, "expansion": expansion},
    )
    assert resp.status_code == 201, resp.text


def abbreviation_keys(stack: Any, sql: Sql, term_id: str) -> list[str]:
    rows = sql(
        stack.contracts_db_url,
        "SELECT key FROM glossary_term_key WHERE term_id = %s AND kind = 'abbreviation' "
        "ORDER BY key",
        term_id,
    )
    return [str(row["key"]) for row in rows]


def list_rows(stack: Any, sql: Sql, org: str) -> int:
    return count(stack, sql, "glossary_abbreviation", "organization_id = %s", org)


async def test_deleting_an_organization_purges_its_abbreviation_list_and_no_other(
    make_stack: MakeStack, sql: Sql
) -> None:
    """The list never blocks: the check lists it as a purge and the delete removes it."""
    async with make_stack() as stack:
        wire_identity(stack)
        admin = bearer(stack.admin_token)
        org = await stack.folder(stack.root_id, f"o{uuid.uuid4().hex[:10]}")
        other = await stack.chain()
        await add_abbreviation(stack, org, "rmt", "remittance")
        await add_abbreviation(stack, org, "ldg", "ledger")
        await add_abbreviation(stack, other.org, "rmt", "remittance")
        # A term of the other Organization keeps the keys its own list gives it.
        kept = (await Glossary(stack, other).approve(other.team, "Remittance Date"))["id"]
        kept_keys = abbreviation_keys(stack, sql, kept)
        assert "rmt date" in kept_keys

        usage = await stack.client.get(usage_url(org), headers=admin)
        assert usage.status_code == 200, usage.text
        assert usage.json()["glossary_abbreviations"] == 2
        check = await stack.identity.get(
            f"/api/v1/identity/folders/{org}/deletion-check", headers=admin
        )
        assert check.status_code == 200, check.text
        assert check.json()["deletable"] is True
        assert check.json()["blockers"] == []
        assert check.json()["purges"] == [{"kind": "glossary_abbreviations", "count": 2}]

        deleted = await stack.identity.delete(f"/api/v1/identity/folders/{org}", headers=admin)
        assert deleted.status_code == 204, deleted.text
        assert list_rows(stack, sql, org) == 0
        assert list_rows(stack, sql, other.org) == 1
        assert abbreviation_keys(stack, sql, kept) == kept_keys
        event = sql(
            stack.contracts_db_url,
            "SELECT after FROM outbox WHERE action = 'folder.purged' AND aggregate_id = %s",
            org,
        )
        assert len(event) == 1
        assert event[0]["after"]["glossary_abbreviations"] == 2
        identity_event = sql(
            stack.identity_db_url,
            "SELECT before FROM outbox WHERE action = 'folder.deleted' AND aggregate_id = %s",
            org,
        )
        assert len(identity_event) == 1
        assert identity_event[0]["before"]["purged"]["glossary_abbreviations"] == 2


async def test_an_organization_list_stays_while_a_term_below_needs_it(
    make_stack: MakeStack, sql: Sql
) -> None:
    """A direct purge of the Organization keeps the list its Team's term still searches by; the
    list goes with the Organization once the folders below are gone."""
    async with make_stack() as stack:
        wire_identity(stack)
        admin = bearer(stack.admin_token)
        chain = await stack.chain()
        glossary = Glossary(stack, chain)
        await add_abbreviation(stack, chain.org, "rmt", "remittance")
        term = await glossary.propose(chain.team, "Remittance Date")
        assert "rmt date" in abbreviation_keys(stack, sql, term["id"])

        for folder in (chain.org, chain.project, chain.team):
            usage = await stack.client.get(usage_url(folder), headers=admin)
            assert usage.status_code == 200, usage.text
            assert usage.json()["glossary_abbreviations"] == 0, folder
        purged = await stack.client.post(purge_url(chain.org), headers=admin)
        assert purged.status_code == 200, purged.text
        assert purged.json()["glossary_abbreviations"] == 0
        assert list_rows(stack, sql, chain.org) == 1
        assert "rmt date" in abbreviation_keys(stack, sql, term["id"])

        # Withdrawn, the term goes with its Team; the list goes with the Organization.
        await glossary_post(stack, f"/proposals/{term['proposal']['id']}/withdraw", glossary.editor)
        for folder in (chain.team, chain.project):
            gone = await stack.identity.delete(f"/api/v1/identity/folders/{folder}", headers=admin)
            assert gone.status_code == 204, gone.text
            assert list_rows(stack, sql, chain.org) == 1
        assert count(stack, sql, "glossary_term", "id = %s", term["id"]) == 0
        check = await stack.identity.get(
            f"/api/v1/identity/folders/{chain.org}/deletion-check", headers=admin
        )
        assert check.status_code == 200, check.text
        assert check.json()["purges"] == [{"kind": "glossary_abbreviations", "count": 1}]
        deleted = await stack.identity.delete(
            f"/api/v1/identity/folders/{chain.org}", headers=admin
        )
        assert deleted.status_code == 204, deleted.text
        assert list_rows(stack, sql, chain.org) == 0


async def _wait_for_an_advisory_lock_wait(stack: Any, sql: Sql) -> None:
    query = (
        "SELECT count(*) AS n FROM pg_stat_activity "
        "WHERE wait_event_type = 'Lock' AND wait_event = 'advisory'"
    )
    for _ in range(200):
        if int(sql(stack.contracts_db_url, query)[0]["n"]) > 0:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the purge never waited for the Organization list lock")


async def test_the_purge_takes_the_list_lock_before_the_term_rows_so_a_list_change_never_deadlocks(
    make_stack: MakeStack, sql: Sql
) -> None:
    """A list change holds the list lock, then share-locks the Organization's terms. A purge that
    started in between waits for the list lock holding no term row, so the change goes on."""
    async with make_stack() as stack:
        admin = bearer(stack.admin_token)
        org = await stack.folder(stack.root_id, f"o{uuid.uuid4().hex[:10]}")
        me = await stack.identity.get("/api/v1/identity/me", headers=admin)
        assert me.status_code == 200, me.text
        owner = str(me.json()["principal_id"])
        # A withdrawn term at the Organization folder, so the purge has a term row to lock.
        made = await glossary_post(
            stack, f"/folders/{org}/terms", stack.admin_token, term_body("Remittance", owner)
        )
        await glossary_post(
            stack, f"/proposals/{made['proposal']['id']}/withdraw", stack.admin_token
        )
        await add_abbreviation(stack, org, "rmt", "remittance")

        engine = create_async_engine(stack.contracts_db_url)
        try:
            async with AsyncSession(engine) as change, change.begin():
                await hold_organization_list(change, uuid.UUID(org))
                purge = asyncio.create_task(stack.client.post(purge_url(org), headers=admin))
                await _wait_for_an_advisory_lock_wait(stack, sql)
                assert not purge.done()
                locked = await change.execute(
                    select(GlossaryTerm.id)
                    .where(organization_terms(uuid.UUID(org)))
                    .with_for_update(read=True)
                )
                assert [str(term_id) for term_id in locked.scalars()] == [made["id"]]
            purged = await asyncio.wait_for(purge, timeout=30)
        finally:
            await engine.dispose()
        assert purged.status_code == 200, purged.text
        assert purged.json()["glossary_terms_withdrawn"] == 1
        assert purged.json()["glossary_abbreviations"] == 1
        assert list_rows(stack, sql, org) == 0
