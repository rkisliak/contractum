"""Phase 20 end to end through the gateway: the business glossary and its approval flow.

"Teams agree business terms in the folder hierarchy; a Data Steward approves every term and every
change with four eyes; every term write is audited."

One journey of ordered steps sharing one per-run world (``journey``): an Organization with one
Project and two Teams, created by the Global admin, and local users that the Organization admin
(not the Global admin) grants their roles (STEW-02):

* ``editor``: Team editor of Team A, proposes terms and changes;
* ``steward``: Data Steward of the Organization, approves with an interactive sign-in;
* ``reader_a`` / ``reader_b``: Team readers of Team A and of Team B (the sibling);
* ``manager``: Policy Manager of the Organization, who reads contract metadata only.

The steps walk every operation of ``/api/v1/glossary`` with at least one 2xx answer, and the
refusals a non-admin persona meets: a PAT approval (STEW-05), a steward's own proposal (STEW-04),
a steward approving a lower classification (STEW-06), a sibling Team reading a term (GLOS-04).
The last steps prove the folder guard (GLOS-02) and poll the public audit query as the Global
admin until every term write is there exactly once, with no meaning or example (GLOS-12).

A review date cannot lie in the past on a live stack, so the overdue list is proven here to answer
the owner and the steward; its contents are proven with a frozen clock in
``contracts/tests/integration/test_glossary_review_by.py``.

Re-runnable on a warm stack: folders, users, term names, abbreviations and canaries are unique per
run (``run`` and the letter tokens), and the world is left in place (other journeys never read it).
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.e2e

IDENTITY = "/api/v1/identity"
FOLDERS = f"{IDENTITY}/folders"
CONTRACTS_API = "/api/v1/contracts"
GLOSSARY = "/api/v1/glossary"
AUDIT_EVENTS = "/api/v1/audit/events"
YAML = "application/yaml"
PROBLEM = "urn:dc:problem:"
AUDIT_WAIT_S = 60.0

Headers = dict[str, str]


def _bearer(token: str) -> Headers:
    return {"Authorization": f"Bearer {token}"}


def _letters(alphabet: str, length: int = 8) -> str:
    """A run token of letters only (one word for the name normaliser), drawn from ``alphabet``."""
    digits = uuid.uuid4().hex[:length]
    return "".join(alphabet[int(d, 16) % len(alphabet)] for d in digits)


def _slug(response: httpx.Response) -> str:
    assert response.headers["content-type"].startswith("application/problem+json"), (
        response.status_code,
        response.headers,
        response.text,
    )
    found = str(response.json()["type"])
    assert found.startswith(PROBLEM), found
    return found.removeprefix(PROBLEM)


def _ok(response: httpx.Response, status: int = 200) -> dict[str, Any]:
    assert response.status_code == status, (
        response.request.method,
        response.request.url.path,
        response.status_code,
        response.text,
    )
    body: dict[str, Any] = response.json()
    return body


CONTENT_KEYS = frozenset({"meaning", "examples", "synonyms", "allowed_values"})


def _keys(value: Any) -> set[str]:
    """Every mapping key at any depth of a JSON value."""
    if isinstance(value, dict):
        found = set(value)
        for item in value.values():
            found |= _keys(item)
        return found
    if isinstance(value, list):
        return set().union(*(_keys(item) for item in value)) if value else set()
    return set()


def _contract_yaml(odcs_id: str, marker: str) -> bytes:
    text = f"""kind: DataContract
id: {odcs_id}
apiVersion: v3.2.0
name: Glossary journey {marker}
version: "1.0.0"
status: active
domain: glossary
description:
  purpose: Phase 20 journey {marker}.
schema:
  - name: balances
    physicalType: table
    properties:
      - name: cust_bal
        logicalType: string
"""
    return text.encode("utf-8")


@dataclass
class Persona:
    user: Any
    principal_id: str


@dataclass
class Journey:
    """The per-run world, plus the ids the steps hand to each other."""

    gateway: httpx.AsyncClient
    admin_tokens: Any
    users: Any
    run: str
    canary: str
    root: str
    org: str
    project: str
    team_a: str
    team_b: str
    org_admin: Persona
    editor: Persona
    steward: Persona
    reader_a: Persona
    reader_b: Persona
    manager: Persona
    ids: dict[str, str] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    # aggregate id -> the change actions its writes must leave in the audit trail, once each.
    expected: dict[str, Counter[str]] = field(default_factory=dict)

    async def admin(self) -> Headers:
        return _bearer(await self.admin_tokens.get())

    async def as_(self, persona: Persona) -> Headers:
        return _bearer(await self.users.token(persona.user))

    def expect(self, aggregate_id: str, *actions: str) -> None:
        self.expected.setdefault(aggregate_id, Counter()).update(actions)

    def body(self, name: str, owner: Persona, **changes: Any) -> dict[str, Any]:
        """A full proposal: every field set, the canary in the meaning and the examples."""
        proposal: dict[str, Any] = {
            "name": name,
            "meaning": f"What the customer holds on the account, journey {self.canary}.",
            "synonyms": [],
            "examples": [f"EX-{self.canary}"],
            "logical_type": "string",
            "format": "^[A-Z]{3}-[0-9]+$",
            "allowed_values": ["OPEN", "CLOSED"],
            "unit": "account",
            "classification": "confidential",
            "pii": True,
            "owner": {"type": "user", "id": owner.principal_id},
            "related_term_ids": [],
        }
        proposal.update(changes)
        return proposal


async def _folder(gateway: httpx.AsyncClient, headers: Headers, parent_id: str, slug: str) -> str:
    created = await gateway.post(
        FOLDERS,
        json={"parent_id": parent_id, "slug": slug, "display_name": f"Phase 20 {slug}"},
        headers=headers,
    )
    return str(_ok(created, 201)["id"])


async def _grant(
    gateway: httpx.AsyncClient, headers: Headers, folder_id: str, persona: Persona, role: str
) -> None:
    granted = await gateway.post(
        f"{FOLDERS}/{folder_id}/grants",
        json={"principal_type": "user", "principal_id": persona.principal_id, "role": role},
        headers=headers,
    )
    _ok(granted, 201)


@pytest_asyncio.fixture(scope="module")
async def journey(
    gateway: httpx.AsyncClient, _admin_tokens: Any, users: Any
) -> AsyncIterator[Journey]:
    admin = _bearer(await _admin_tokens.get())
    roots = _ok(await gateway.get(FOLDERS, params={"limit": 1}, headers=admin))
    root = roots["items"][0]
    assert root["kind"] == "root", root
    run = uuid.uuid4().hex[:10]
    org = await _folder(gateway, admin, str(root["id"]), f"p20-{run}")
    project = await _folder(gateway, admin, org, "finance")
    team_a = await _folder(gateway, admin, project, "ledger")
    team_b = await _folder(gateway, admin, project, "billing")

    async def persona(prefix: str) -> Persona:
        user = await users.create(prefix)
        return Persona(user=user, principal_id=user.principal_id)

    world = Journey(
        gateway=gateway,
        admin_tokens=_admin_tokens,
        users=users,
        run=run,
        canary=_letters("abcdefghijklmnop", 12),
        root=str(root["id"]),
        org=org,
        project=project,
        team_a=team_a,
        team_b=team_b,
        org_admin=await persona("p20oa"),
        editor=await persona("p20ed"),
        steward=await persona("p20st"),
        reader_a=await persona("p20ra"),
        reader_b=await persona("p20rb"),
        manager=await persona("p20pm"),
    )
    await _grant(gateway, admin, org, world.org_admin, "org_admin")
    yield world
    # The ROOT term is company-wide: deprecated afterwards, or every user of the stack would see a
    # new "Ledger Account ..." term after each run. After the audit step, so its counts stay exact.
    if "root" in world.ids:
        admin = _bearer(await _admin_tokens.get())
        _ok(await gateway.post(f"{GLOSSARY}/terms/{world.ids['root']}/deprecate", headers=admin))


async def _propose(
    j: Journey, persona: Persona, folder_id: str, body: dict[str, Any]
) -> dict[str, Any]:
    created = await j.gateway.post(
        f"{GLOSSARY}/folders/{folder_id}/terms", json=body, headers=await j.as_(persona)
    )
    term = _ok(created, 201)
    assert term["state"] == "proposed", term
    assert term["proposal"]["version"] == "1.0", term
    return term


async def _approve(
    j: Journey, headers: Headers, version_id: str, body: dict[str, Any] | None = None
) -> httpx.Response:
    return await j.gateway.post(
        f"{GLOSSARY}/proposals/{version_id}/approve", json=body or {}, headers=headers
    )


async def _search(j: Journey, persona: Persona, **params: Any) -> list[dict[str, Any]]:
    listed = _ok(
        await j.gateway.get(
            f"{GLOSSARY}/terms", params={"limit": 100, **params}, headers=await j.as_(persona)
        )
    )
    items: list[dict[str, Any]] = listed["items"]
    return items


# --- 1. roles: the Organization admin grants them; a steward reads full contracts -----------------


async def test_the_org_admin_grants_the_data_steward_who_reads_full_contracts(
    journey: Journey,
) -> None:
    """STEW-02: an Organization admin grants Data Steward. STEW-01: the steward reads the whole
    contract in its folders, while a Policy Manager there still reads metadata only."""
    j, gw = journey, journey.gateway
    org_admin = await j.as_(j.org_admin)
    await _grant(gw, org_admin, j.org, j.steward, "data_steward")
    await _grant(gw, org_admin, j.org, j.manager, "policy_manager")
    await _grant(gw, org_admin, j.team_a, j.editor, "team_editor")
    await _grant(gw, org_admin, j.team_a, j.reader_a, "team_reader")
    await _grant(gw, org_admin, j.team_b, j.reader_b, "team_reader")
    grants = _ok(await gw.get(f"{FOLDERS}/{j.org}/grants", headers=org_admin))
    roles = {(g["principal_id"], g["role"]) for g in grants["items"]}
    assert (j.steward.principal_id, "data_steward") in roles, grants

    created = await gw.post(
        f"{CONTRACTS_API}/folders/{j.team_a}/contracts",
        content=_contract_yaml(f"urn:datacontract:phase20:{uuid.uuid4()}", j.canary),
        headers={**await j.as_(j.editor), "Content-Type": YAML},
    )
    contract_id = str(_ok(created, 201)["contract"]["id"])
    contract = f"{CONTRACTS_API}/contracts/{contract_id}"

    document = await gw.get(f"{contract}/document", headers=await j.as_(j.steward))
    assert document.status_code == 200, document.text
    assert f"Phase 20 journey {j.canary}" in document.text
    steward_meta = _ok(await gw.get(contract, headers=await j.as_(j.steward)))
    assert steward_meta["content_redacted"] is False, steward_meta

    manager = await j.as_(j.manager)
    assert _ok(await gw.get(contract, headers=manager))["content_redacted"] is True
    hidden = await gw.get(f"{contract}/document", headers=manager)
    assert hidden.status_code == 404, hidden.text
    assert _slug(hidden) == "not-found"


# --- 2. propose and approve: four eyes, interactive only ------------------------------------------


async def test_terms_are_proposed_and_approved_with_four_eyes_and_an_interactive_session(
    journey: Journey,
) -> None:
    """GLOS-01, STEW-04, STEW-05: a Global admin's own approval is flagged; an editor proposes a
    term with every field; a steward's PAT is refused, its session approves; a steward never
    approves its own proposal."""
    j, gw = journey, journey.gateway
    admin = await j.admin()
    steward = await j.as_(j.steward)

    # A company-wide term at ROOT, proposed and approved by the Global admin: flagged.
    j.names["root"] = f"Ledger Account {_letters('abcdefghijklmnop').capitalize()}"
    created = await gw.post(
        f"{GLOSSARY}/folders/{j.root}/terms",
        json=j.body(j.names["root"], j.editor, classification="internal", pii=False),
        headers=admin,
    )
    root_term = _ok(created, 201)
    j.ids["root"] = str(root_term["id"])
    approved = _ok(await _approve(j, admin, str(root_term["proposal"]["id"])))
    assert approved["state"] == "approved", approved
    assert approved["current_version"]["version"] == "1.0", approved
    assert approved["current_version"]["self_approved"] is True, approved
    j.expect(j.ids["root"], "glossary_term.proposed", "glossary_term.version_approved")

    # The editor proposes a term with every field, related to the ROOT term.
    tok = _letters("abcdefghijklmnop")
    j.names["tok"] = tok
    j.names["main"] = f"Customer Balance {tok.capitalize()}"
    term = await _propose(
        j,
        j.editor,
        j.team_a,
        j.body(
            j.names["main"],
            j.editor,
            synonyms=[f"Client Funds {tok.capitalize()}"],
            related_term_ids=[j.ids["root"]],
        ),
    )
    j.ids["main"] = str(term["id"])
    proposal_id = str(term["proposal"]["id"])
    assert term["proposal"]["examples"] == [f"EX-{j.canary}"], term
    assert term["proposal"]["related_term_ids"] == [j.ids["root"]], term
    j.expect(j.ids["main"], "glossary_term.proposed")

    # The steward's queue holds it; a PAT of the steward cannot approve it (STEW-05).
    queue = _ok(await gw.get(f"{GLOSSARY}/review-queue", headers=steward))
    assert proposal_id in {i["version_id"] for i in queue["items"]}, queue
    pat = _ok(
        await gw.post(
            f"{IDENTITY}/pats",
            json={
                "name": f"p20-{j.run}",
                "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            },
            headers=steward,
        ),
        201,
    )
    refused = await _approve(j, _bearer(str(pat["token"])), proposal_id)
    assert refused.status_code == 403, refused.text
    assert _slug(refused) == "interactive-session-required"
    revoked = await gw.delete(f"{IDENTITY}/pats/{pat['id']}", headers=steward)
    assert revoked.status_code == 204, revoked.text

    decided = _ok(await _approve(j, steward, proposal_id))
    assert decided["state"] == "approved", decided
    assert decided["current_version"]["version"] == "1.0", decided
    assert decided["current_version"]["self_approved"] is False, decided
    assert decided["current_version"]["decided_by"] == j.steward.principal_id, decided
    j.expect(j.ids["main"], "glossary_term.version_approved")

    # A steward never approves its own proposal (STEW-04); the Global admin may approve it.
    j.names["own"] = f"Opening Balance {_letters('abcdefghijklmnop').capitalize()}"
    own = await _propose(j, j.steward, j.team_a, j.body(j.names["own"], j.steward))
    j.ids["own"] = str(own["id"])
    own_version = str(own["proposal"]["id"])
    self_approval = await _approve(j, steward, own_version)
    assert self_approval.status_code == 403, self_approval.text
    assert _slug(self_approval) == "self-approval-refused"
    queue = _ok(await gw.get(f"{GLOSSARY}/review-queue", headers=steward))
    assert own_version not in {i["version_id"] for i in queue["items"]}, queue
    by_admin = _ok(await _approve(j, admin, own_version))
    assert by_admin["current_version"]["self_approved"] is False, by_admin
    j.expect(j.ids["own"], "glossary_term.proposed", "glossary_term.version_approved")

    # One name per folder chain: the ROOT term's name is taken for Team A (GLOS-05).
    clash = await gw.post(
        f"{GLOSSARY}/folders/{j.team_a}/terms",
        json=j.body(j.names["root"], j.editor),
        headers=await j.as_(j.editor),
    )
    assert clash.status_code == 409, clash.text
    assert _slug(clash) == "term-name-taken"
    assert clash.json()["conflicting_term"]["id"] == j.ids["root"], clash.text


# --- 3. changes: minor, breaking and a lower classification ---------------------------------------


async def test_changes_are_classified_numbered_and_a_downgrade_needs_the_global_admin(
    journey: Journey,
) -> None:
    """GLOS-03, STEW-03, STEW-06: the change check and the server's verdict, minor 1.1 and breaking
    2.0, the queue, its count and the review page, and a lower classification that only the
    Global admin approves (flagged)."""
    j, gw = journey, journey.gateway
    editor, steward, admin = await j.as_(j.editor), await j.as_(j.steward), await j.admin()
    term_url = f"{GLOSSARY}/terms/{j.ids['main']}"
    tok = j.names["tok"].capitalize()
    base = j.body(
        j.names["main"],
        j.editor,
        synonyms=[f"Client Funds {tok}"],
        related_term_ids=[j.ids["root"]],
    )

    minor = {**base, "meaning": f"The balance the customer holds, journey {j.canary}."}
    check = _ok(await gw.post(f"{term_url}/change-check", json=minor, headers=editor))
    assert check == {
        "change": "minor",
        "reason_codes": ["meaning_changed"],
        "classification_lowered": False,
        "provisional_version": "1.1",
    }, check
    proposed = _ok(await gw.post(f"{term_url}/proposals", json=minor, headers=editor), 201)
    assert proposed["proposal"]["computed_change"] == "minor", proposed
    assert (
        _ok(await _approve(j, steward, str(proposed["proposal"]["id"])))["current_version"][
            "version"
        ]
        == "1.1"
    )

    breaking = {**minor, "unit": "currency"}
    check = _ok(await gw.post(f"{term_url}/change-check", json=breaking, headers=editor))
    assert (check["change"], check["provisional_version"]) == ("breaking", "2.0"), check
    proposed = _ok(await gw.post(f"{term_url}/proposals", json=breaking, headers=editor), 201)
    assert (
        _ok(await _approve(j, steward, str(proposed["proposal"]["id"])))["current_version"][
            "version"
        ]
        == "2.0"
    )

    lowered = {**breaking, "classification": "internal"}
    check = _ok(await gw.post(f"{term_url}/change-check", json=lowered, headers=editor))
    assert check["classification_lowered"] is True, check
    proposed = _ok(await gw.post(f"{term_url}/proposals", json=lowered, headers=editor), 201)
    downgrade = str(proposed["proposal"]["id"])
    j.expect(j.ids["main"], *["glossary_term.version_proposed"] * 3)
    j.expect(j.ids["main"], *["glossary_term.version_approved"] * 2)

    # A second open proposal is refused while this one waits.
    second = await gw.post(f"{term_url}/proposals", json=minor, headers=editor)
    assert second.status_code == 409, second.text
    assert _slug(second) == "term-has-pending-proposal"

    # The steward finds it flagged in the queue, counted in the summary, and reads the review page.
    queue = _ok(await gw.get(f"{GLOSSARY}/review-queue", headers=steward))
    item = next(i for i in queue["items"] if i["version_id"] == downgrade)
    assert item["flags"] == {"own": False, "classification_lowered": True}, item
    assert (item["base_version"], item["version"]) == ("2.0", "3.0"), item
    summary = _ok(await gw.get(f"{GLOSSARY}/review-queue/summary", headers=steward))
    assert summary["pending"] >= 1, summary
    detail = _ok(await gw.get(f"{GLOSSARY}/proposals/{downgrade}", headers=steward))
    assert detail["base"]["version"] == "2.0", detail
    assert "classification_changed" in detail["reason_codes"], detail
    assert (detail["can_approve"], detail["can_reject"]) == (False, True), detail
    assert detail["approve_blocked_reason"] == "downgrade", detail

    refused = await _approve(j, steward, downgrade)
    assert refused.status_code == 403, refused.text
    assert _slug(refused) == "classification-downgrade-refused"
    approved = _ok(await _approve(j, admin, downgrade))
    assert approved["current_version"]["version"] == "3.0", approved
    assert approved["current_version"]["classification_lowered"] is True, approved
    assert approved["current_version"]["classification"] == "internal", approved
    j.expect(j.ids["main"], "glossary_term.version_approved")

    # A major resolves to its newest minor, major.minor to exactly that version.
    by_major = _ok(await gw.get(f"{term_url}/versions/1", headers=editor))
    assert by_major["version"] == "1.1", by_major
    exact = _ok(await gw.get(f"{term_url}/versions/1.0", headers=editor))
    assert (exact["version"], exact["state"]) == ("1.0", "superseded"), exact
    # The stable address a contract links to names the major only.
    assert exact["stable_url"] == f"{term_url}/versions/1", exact


# --- 4. reject, propose again, withdraw, deprecate; my proposals and notices ----------------------


async def test_reject_propose_again_withdraw_deprecate_and_the_proposers_lists(
    journey: Journey,
) -> None:
    """GLOS-02, STEW-03, D-10: a rejected term is proposed again and approved, a proposal is
    withdrawn, a term is deprecated with a successor; the editor reads its proposals and the
    decisions, and dismisses one."""
    j, gw = journey, journey.gateway
    editor, steward = await j.as_(j.editor), await j.as_(j.steward)

    j.names["again"] = f"Closing Balance {_letters('abcdefghijklmnop').capitalize()}"
    body = j.body(j.names["again"], j.editor)
    first = await _propose(j, j.editor, j.team_a, body)
    j.ids["again"] = str(first["id"])
    rejected_version = str(first["proposal"]["id"])
    reason = f"Use the ledger wording, journey {j.canary}."
    rejected = _ok(
        await gw.post(
            f"{GLOSSARY}/proposals/{rejected_version}/reject",
            json={"reason": reason},
            headers=steward,
        )
    )
    assert rejected["state"] == "rejected", rejected
    again = _ok(
        await gw.post(
            f"{GLOSSARY}/terms/{j.ids['again']}/proposals",
            json={**body, "meaning": f"The balance at the end of the day, {j.canary}."},
            headers=editor,
        ),
        201,
    )
    assert (again["id"], again["state"]) == (j.ids["again"], "proposed"), again
    _ok(await _approve(j, steward, str(again["proposal"]["id"])))
    j.expect(
        j.ids["again"],
        "glossary_term.proposed",
        "glossary_term.version_rejected",
        "glossary_term.proposed",
        "glossary_term.version_approved",
    )

    j.names["withdrawn"] = f"Draft Balance {_letters('abcdefghijklmnop').capitalize()}"
    withdrawn_term = await _propose(j, j.editor, j.team_a, j.body(j.names["withdrawn"], j.editor))
    j.ids["withdrawn"] = str(withdrawn_term["id"])
    withdrawn_version = str(withdrawn_term["proposal"]["id"])
    not_yours = await gw.post(f"{GLOSSARY}/proposals/{withdrawn_version}/withdraw", headers=steward)
    assert not_yours.status_code == 403, not_yours.text
    assert _slug(not_yours) == "proposal-not-yours"
    withdrawn = _ok(
        await gw.post(f"{GLOSSARY}/proposals/{withdrawn_version}/withdraw", headers=editor)
    )
    assert withdrawn["state"] == "withdrawn", withdrawn
    j.expect(j.ids["withdrawn"], "glossary_term.proposed", "glossary_term.proposal_withdrawn")

    deprecated = _ok(
        await gw.post(
            f"{GLOSSARY}/terms/{j.ids['again']}/deprecate",
            json={"replaced_by_term_id": j.ids["main"]},
            headers=steward,
        )
    )
    assert deprecated["state"] == "deprecated", deprecated
    j.expect(j.ids["again"], "glossary_term.deprecated")
    still = _ok(await gw.get(f"{GLOSSARY}/terms/{j.ids['again']}/versions/1", headers=editor))
    assert still["version"] == "1.0", still

    mine = _ok(await gw.get(f"{GLOSSARY}/my-proposals", params={"limit": 100}, headers=editor))
    states = {(i["version_id"], i["state"]) for i in mine["items"]}
    assert (withdrawn_version, "withdrawn") in states, mine
    rejected_item = next(i for i in mine["items"] if i["version_id"] == rejected_version)
    assert rejected_item["rejection_reason"] == reason, rejected_item
    assert rejected_item["withdrawable"] is False, rejected_item

    notices = _ok(await gw.get(f"{GLOSSARY}/notices", params={"limit": 100}, headers=editor))
    outcomes = {(i["version_id"], i["outcome"]) for i in notices["items"]}
    assert (rejected_version, "rejected") in outcomes, notices
    assert any(o == "approved" for _, o in outcomes), notices
    dismissed = _ok(await gw.post(f"{GLOSSARY}/notices/{rejected_version}/dismiss", headers=editor))
    assert dismissed == {"version_id": rejected_version, "dismissed": True}, dismissed
    after = _ok(await gw.get(f"{GLOSSARY}/notices", params={"limit": 100}, headers=editor))
    assert rejected_version not in {i["version_id"] for i in after["items"]}, after


# --- 5. who sees what; list, search and similar ---------------------------------------------------


async def test_terms_are_visible_down_the_chain_and_hidden_from_a_sibling_team(
    journey: Journey,
) -> None:
    """GLOS-04, GLOS-05, GLOS-06, GLOS-07: a Team reads the ROOT term and its own; the sibling Team
    gets 404 and no search hit; search forgives typos and matches synonyms and built-in
    abbreviations; the A-Z letters and the similar-terms check."""
    j, gw = journey, journey.gateway
    tok = j.names["tok"]
    reader_a, reader_b = await j.as_(j.reader_a), await j.as_(j.reader_b)

    root_term = _ok(await gw.get(f"{GLOSSARY}/terms/{j.ids['root']}", headers=reader_a))
    assert root_term["folder_id"] == j.root, root_term
    main = _ok(await gw.get(f"{GLOSSARY}/terms/{j.ids['main']}", headers=reader_a))
    assert main["related"] == [
        {"id": j.ids["root"], "name": j.names["root"], "state": "approved"}
    ], main
    assert main["pending_proposal"] is None, main
    assert _ok(await gw.get(f"{GLOSSARY}/terms/{j.ids['root']}", headers=reader_b))["id"]

    hidden = await gw.get(f"{GLOSSARY}/terms/{j.ids['main']}", headers=reader_b)
    assert hidden.status_code == 404, hidden.text
    assert _slug(hidden) == "not-found"
    pinned = await gw.get(f"{GLOSSARY}/terms/{j.ids['main']}/versions/1", headers=reader_b)
    assert pinned.status_code == 404, pinned.text
    assert j.ids["main"] not in {i["id"] for i in await _search(j, j.reader_b, q=tok)}
    assert j.ids["main"] not in {i["id"] for i in await _search(j, j.reader_b, q=tok, state="any")}

    typo = await _search(j, j.reader_a, q=f"custimer balancr {tok}")
    assert j.ids["main"] in {i["id"] for i in typo}, typo
    synonym = await _search(j, j.reader_a, q=f"client funds {tok}")
    hit = next(i for i in synonym if i["id"] == j.ids["main"])
    assert hit["matched"]["kind"] == "synonym", hit
    short = await _search(j, j.reader_a, q=f"cust bal {tok}")
    hit = next(i for i in short if i["id"] == j.ids["main"])
    assert hit["matched"]["kind"] == "abbreviation", hit
    assert (hit["classification"], hit["pii"], hit["overdue"]) == ("internal", True, False), hit

    listed = _ok(
        await gw.get(
            f"{GLOSSARY}/terms",
            params={"folder_id": j.team_a, "letter": "C", "limit": 100},
            headers=reader_a,
        )
    )
    assert j.ids["main"] in {i["id"] for i in listed["items"]}, listed
    assert "C" in listed["letters"], listed
    assert all(i["name"].startswith("C") for i in listed["items"]), listed
    deprecated = await _search(j, j.reader_a, state="deprecated", folder_id=j.team_a)
    assert [i["id"] for i in deprecated] == [j.ids["again"]], deprecated

    similar = _ok(
        await gw.get(
            f"{GLOSSARY}/similar",
            params={"name": j.names["main"], "folder_id": j.team_a},
            headers=await j.as_(j.editor),
        )
    )
    first = similar["items"][0]
    assert (first["id"], first["reason"], first["blocking"]) == (
        j.ids["main"],
        "same_name",
        True,
    ), similar
    unreadable = await gw.get(
        f"{GLOSSARY}/similar",
        params={"name": j.names["main"], "folder_id": j.team_a},
        headers=reader_b,
    )
    assert unreadable.status_code == 404, unreadable.text


# --- 6. versions and history ----------------------------------------------------------------------


async def test_versions_and_the_history_without_content(journey: Journey) -> None:
    """GLOS-11, GLOS-12: readers see approved and superseded versions, proposers also the
    proposals; the history names who did what and never carries the meaning or examples."""
    j, gw = journey, journey.gateway
    term_url = f"{GLOSSARY}/terms/{j.ids['main']}"

    seen = _ok(await gw.get(f"{term_url}/versions", headers=await j.as_(j.reader_a)))
    assert [i["version"] for i in seen["items"]] == ["3.0", "2.0", "1.1", "1.0"], seen
    assert {i["state"] for i in seen["items"]} == {"approved", "superseded"}, seen
    full = _ok(await gw.get(f"{term_url}/versions", headers=await j.as_(j.steward)))
    assert len(full["items"]) == 4, full  # every proposal of this term was approved

    again = _ok(
        await gw.get(f"{GLOSSARY}/terms/{j.ids['again']}/versions", headers=await j.as_(j.editor))
    )
    states = [i["state"] for i in again["items"]]
    assert sorted(states) == ["approved", "rejected"], again
    rejected = next(i for i in again["items"] if i["state"] == "rejected")
    assert rejected["decision_reason"].startswith("Use the ledger wording"), rejected

    history = await gw.get(f"{term_url}/history", headers=await j.as_(j.editor))
    body = _ok(history)
    actions = Counter(i["action"] for i in body["items"])
    assert actions == Counter(
        {
            "glossary_term.proposed": 1,
            "glossary_term.version_proposed": 3,
            "glossary_term.version_approved": 4,
        }
    ), body
    lowered = [i for i in body["items"] if i["classification_lowered"]]
    assert sorted((i["action"], i["version"]) for i in lowered) == [
        ("glossary_term.version_approved", "3.0"),
        ("glossary_term.version_proposed", "3.0"),
    ], body
    assert j.canary not in history.text
    for item in body["items"]:
        assert not CONTENT_KEYS & set(item), item

    reader_history = await gw.get(f"{term_url}/history", headers=await j.as_(j.reader_a))
    assert reader_history.status_code == 404, reader_history.text


# --- 7. review dates ------------------------------------------------------------------------------


async def test_the_overdue_list_answers_and_the_owner_confirms_without_a_new_version(
    journey: Journey,
) -> None:
    """GLOS-08: the overdue list answers the owner and the steward; the owner's confirmation moves
    the review date and records who confirmed, with no new version."""
    j, gw = journey, journey.gateway
    editor = await j.as_(j.editor)
    for persona in (j.editor, j.steward):
        overdue = _ok(await gw.get(f"{GLOSSARY}/overdue", headers=await j.as_(persona)))
        assert isinstance(overdue["items"], list), overdue
        assert j.ids["main"] not in {i["term_id"] for i in overdue["items"]}, overdue

    review_by = (date.today() + timedelta(days=400)).isoformat()
    confirmed = _ok(
        await gw.post(
            f"{GLOSSARY}/terms/{j.ids['main']}/confirm",
            json={"review_by": review_by},
            headers=editor,
        )
    )
    assert confirmed["review_by"] == review_by, confirmed
    assert confirmed["last_confirmed_by"] == j.editor.principal_id, confirmed
    assert confirmed["current_version"]["version"] == "3.0", confirmed
    j.expect(j.ids["main"], "glossary_term.review_confirmed")

    reader = await gw.post(
        f"{GLOSSARY}/terms/{j.ids['main']}/confirm", json={}, headers=await j.as_(j.reader_a)
    )
    assert reader.status_code == 403, reader.text
    versions = _ok(await gw.get(f"{GLOSSARY}/terms/{j.ids['main']}/versions", headers=editor))
    assert len(versions["items"]) == 4, versions


# --- 8. import ------------------------------------------------------------------------------------


async def test_a_steward_checks_and_imports_a_csv_of_proposals(journey: Journey) -> None:
    """GLOS-09: the dry run lists a bad row and writes nothing, the real import of that file is
    422 with the same errors, a clean file imports every row as a proposal."""
    j, gw = journey, journey.gateway
    steward = await j.as_(j.steward)
    url = f"{GLOSSARY}/folders/{j.team_a}/imports"
    headers = {**steward, "Content-Type": "text/csv"}
    tok = _letters("abcdefghijklmnop").capitalize()
    header = "name,meaning,logical_type,classification,pii,owner,synonyms"
    owner = j.steward.user.username
    good = f"Import Amount {tok},What one import row costs.,number,internal,no,{owner},"
    bad = f"Import Count {tok},How many rows came in.,integer,public,no,nobody-{j.run},"
    other = f"Import Date {tok},When the import ran.,date,public,no,{owner},Load Day {tok}"

    checked = _ok(await gw.post(url, content=f"{header}\n{good}\n{bad}\n", headers=headers))
    assert (checked["dry_run"], checked["rows"], checked["ready"]) == (True, 2, 1), checked
    assert checked["imported"] == 0, checked
    assert checked["import_id"] is None, checked
    assert checked["term_ids"] == [], checked
    assert [(e["row"], e["field"]) for e in checked["errors"]] == [(2, "owner")], checked
    assert f"nobody-{j.run}" not in json.dumps(checked)

    refused = await gw.post(
        url, params={"dry_run": "false"}, content=f"{header}\n{good}\n{bad}\n", headers=headers
    )
    assert refused.status_code == 422, refused.text
    assert _slug(refused) == "import-invalid"
    assert [(e["row"], e["field"]) for e in refused.json()["row_errors"]] == [(2, "owner")]

    clean = f"{header}\n{good}\n{other}\n"
    imported = _ok(
        await gw.post(url, params={"dry_run": "false"}, content=clean, headers=headers), 201
    )
    assert (imported["dry_run"], imported["imported"]) == (False, 2), imported
    j.ids["import"] = str(imported["import_id"])
    j.expect(j.ids["import"], "glossary_import.completed")
    for term_id in imported["term_ids"]:
        term = _ok(await gw.get(f"{GLOSSARY}/terms/{term_id}", headers=steward))
        assert (term["state"], term["proposal"]["proposed_by"]) == (
            "proposed",
            j.steward.principal_id,
        ), term
        history = _ok(await gw.get(f"{GLOSSARY}/terms/{term_id}/history", headers=steward))
        assert [i["action"] for i in history["items"]] == ["glossary_import.completed"], history


# --- 9. abbreviations -----------------------------------------------------------------------------


async def test_an_organization_abbreviation_changes_search_for_its_terms(journey: Journey) -> None:
    """GLOS-10: a steward adds a short form to the Organization's list; search finds the
    Organization's term by it at once and stops when it is removed; the built-in list is listed."""
    j, gw = journey, journey.gateway
    steward = await j.as_(j.steward)
    # Disjoint alphabets: the short form shares no trigram with the word it stands for.
    word = _letters("abcdefghijklmnop")
    abbr = _letters("qrstuvwxyz", 6)
    term = await _propose(j, j.editor, j.team_a, j.body(word.capitalize(), j.editor))
    j.ids["abbr_term"] = str(term["id"])
    _ok(await _approve(j, steward, str(term["proposal"]["id"])))
    j.expect(j.ids["abbr_term"], "glossary_term.proposed", "glossary_term.version_approved")
    assert j.ids["abbr_term"] not in {i["id"] for i in await _search(j, j.reader_a, q=abbr)}

    lists = f"{GLOSSARY}/organizations/{j.org}/abbreviations"
    added = _ok(await gw.post(lists, json={"abbr": abbr, "expansion": word}, headers=steward), 201)
    assert (added["source"], added["organization_id"]) == ("organization", j.org), added
    j.ids["abbreviation"] = str(added["id"])
    duplicate = await gw.post(lists, json={"abbr": abbr, "expansion": word}, headers=steward)
    assert duplicate.status_code == 409, duplicate.text
    assert _slug(duplicate) == "abbreviation-exists"
    listed = _ok(
        await gw.get(
            f"{GLOSSARY}/abbreviations",
            params={"organization_id": j.org, "limit": 100},
            headers=await j.as_(j.reader_a),
        )
    )
    rows = {(i["abbr"], i["source"]) for i in listed["items"]}
    assert (abbr, "organization") in rows, listed
    assert ("amt", "builtin") in rows, listed
    sibling = _ok(
        await gw.get(
            f"{GLOSSARY}/abbreviations",
            params={"q": abbr, "limit": 100},
            headers=await j.as_(j.reader_b),
        )
    )
    assert abbr in {i["abbr"] for i in sibling["items"]}, sibling  # same Organization, other Team

    found = await _search(j, j.reader_a, q=abbr)
    hit = next(i for i in found if i["id"] == j.ids["abbr_term"])
    assert hit["matched"] == {"kind": "abbreviation", "value": abbr}, hit

    removed = await gw.delete(f"{lists}/{j.ids['abbreviation']}", headers=steward)
    assert removed.status_code == 204, removed.text
    j.expect(j.ids["abbreviation"], "glossary_abbreviation.added", "glossary_abbreviation.removed")
    assert j.ids["abbr_term"] not in {i["id"] for i in await _search(j, j.reader_a, q=abbr)}


# --- 10. the folder guard and the audit trail -----------------------------------------------------


async def test_a_folder_holding_terms_cannot_be_deleted(journey: Journey) -> None:
    """GLOS-02: Team A holds approved, deprecated and proposed terms, so its delete is refused
    with a glossary_terms blocker, and the deletion check says the same."""
    j, gw = journey, journey.gateway
    admin = await j.admin()
    check = _ok(await gw.get(f"{FOLDERS}/{j.team_a}/deletion-check", headers=admin))
    assert check["deletable"] is False, check
    blockers = {b["kind"]: b["count"] for b in check["blockers"]}
    assert blockers.get("glossary_terms", 0) >= 5, check
    refused = await gw.delete(f"{FOLDERS}/{j.team_a}", headers=admin)
    assert refused.status_code == 409, refused.text
    assert _slug(refused) == "folder-not-empty"
    kinds = {b["kind"] for b in refused.json()["blockers"]}
    assert "glossary_terms" in kinds, refused.text
    assert _ok(await gw.get(f"{FOLDERS}/{j.team_a}", headers=admin))["id"] == j.team_a


async def test_every_term_write_is_audited_once_without_content(
    journey: Journey, wait_for: Callable[..., Awaitable[Any]]
) -> None:
    """GLOS-12: the public audit query, as the Global admin, holds each write of this journey
    exactly once with its glossary action, and no event carries the meaning or the examples."""
    j, gw = journey, journey.gateway
    admin = await j.admin()
    expected = {aggregate: Counter(actions) for aggregate, actions in j.expected.items()}
    assert len(expected) >= 7, expected

    async def trail() -> dict[str, list[dict[str, Any]]] | None:
        found: dict[str, list[dict[str, Any]]] = {}
        for aggregate in expected:
            page = await gw.get(
                AUDIT_EVENTS,
                params={"aggregate_id": aggregate, "category": "change", "limit": 200},
                headers=admin,
            )
            assert page.status_code == 200, page.text
            found[aggregate] = page.json()["items"]
        actual = {a: Counter(e["action"] for e in events) for a, events in found.items()}
        return found if actual == expected else None

    try:
        found = await wait_for(trail, AUDIT_WAIT_S, description="the glossary audit trail")
    except AssertionError:
        actual: dict[str, Counter[str]] = {}
        for aggregate in expected:
            page = await gw.get(
                AUDIT_EVENTS,
                params={"aggregate_id": aggregate, "category": "change", "limit": 200},
                headers=admin,
            )
            actual[aggregate] = Counter(e["action"] for e in page.json()["items"])
        raise AssertionError({"expected": expected, "actual": actual}) from None

    for aggregate, events in found.items():
        assert len({e["event_id"] for e in events}) == len(events), events
        serialised = json.dumps(events)
        assert j.canary not in serialised, aggregate
        for event in events:
            assert not CONTENT_KEYS & _keys(event), event
    root_approval = next(
        e for e in found[j.ids["root"]] if e["action"] == "glossary_term.version_approved"
    )
    assert root_approval["after"]["version"]["self_approved"] is True, root_approval
    lowered = [
        e["after"]["version"]["classification_lowered"]
        for e in found[j.ids["main"]]
        if e["action"] == "glossary_term.version_approved"
    ]
    assert sorted(lowered) == [False, False, False, True], found[j.ids["main"]]
