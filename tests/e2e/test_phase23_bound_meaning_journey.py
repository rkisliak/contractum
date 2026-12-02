"""Phases 21 to 23 end to end through the gateway: bound meaning, its impact and candidates.

"A contract column binds an approved glossary term; owners see where a term is used, what a
pending change would affect and which bound terms moved on; a folder can require bindings; a
steward turns detected column look-alikes into proposed terms."

One journey of ordered steps sharing one per-run world (``journey``): an Organization with one
Project and one Team, created by the Global admin, and local users granted their roles:

* ``editor``: Team editor, proposes the term and publishes the bound contract;
* ``steward``: Data Steward of the Organization, approves, previews impact, curates candidates;
* ``reader``: Team reader, reads the meanings of the published version and the folder switch;
* ``manager``: Policy Manager of the Organization, sets and clears the folder's glossary switch.

The steps walk every bound-meaning operation with at least one 2xx answer: the editor's
term-match hints, Where used, the version meanings, the impact preview of a pending breaking
change, the glossary updates of one contract and of the editor's Home page, the per-folder
glossary switch, and the candidate flow (upload dry run and real, list, detail, fix the meaning,
merge, dismiss, promote). Candidates come from the detector, which the real upload wakes; the
step polls until they appear.

Re-runnable on a warm stack and leaves shared state as found: folders, users, term names, column
names and tables are unique per run; the switch is set on the per-run Team only and cleared at
the end; the approved term is deprecated and the promoted proposal withdrawn, so no review queue
or Home page keeps them. ROOT is never governed or written.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.e2e

IDENTITY = "/api/v1/identity"
FOLDERS = f"{IDENTITY}/folders"
CONTRACTS_API = "/api/v1/contracts"
CONTRACTS = f"{CONTRACTS_API}/contracts"
GLOSSARY = "/api/v1/glossary"
VALIDATION = "/api/v1/validation"
YAML = "application/yaml"
PROBLEM = "urn:dc:problem:"
DETECT_WAIT_S = 120.0
ALPHABET = "abcdefghijklmnop"  # no "s": the name key singularises a trailing one

Headers = dict[str, str]


def _bearer(token: str) -> Headers:
    return {"Authorization": f"Bearer {token}"}


def _letters(length: int = 8) -> str:
    """A run token of letters only (one word for the name normaliser)."""
    digits = uuid.uuid4().hex[:length]
    return "".join(ALPHABET[int(d, 16) % len(ALPHABET)] for d in digits)


def _slug(response: httpx.Response) -> str:
    assert response.headers["content-type"].startswith("application/problem+json"), (
        response.status_code,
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


def _bound_yaml(odcs_id: str, marker: str, column: str, term_id: str) -> bytes:
    """A contract whose ``column`` binds major 1 of the term and conforms to it."""
    url = f"https://contractum.example/api/v1/glossary/terms/{term_id}/versions/1"
    text = f"""kind: DataContract
id: {odcs_id}
apiVersion: v3.2.0
name: Bound meaning {marker}
version: "1.0.0"
status: active
domain: glossary
description:
  purpose: Phase 23 journey {marker}.
schema:
  - name: ledger
    physicalType: table
    properties:
      - name: {column}
        logicalType: string
        classification: internal
        authoritativeDefinitions:
          - type: glossary
            url: {url}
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
    org: str
    project: str
    team: str
    editor: Persona
    steward: Persona
    reader: Persona
    manager: Persona
    ids: dict[str, str] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)

    async def admin(self) -> Headers:
        return _bearer(await self.admin_tokens.get())

    async def as_(self, persona: Persona) -> Headers:
        return _bearer(await self.users.token(persona.user))

    def term_body(self, name: str, owner: Persona, **changes: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": name,
            "meaning": f"The amount booked on the ledger line, journey {self.canary}.",
            "logical_type": "string",
            "classification": "internal",
            "pii": False,
            "owner": {"type": "user", "id": owner.principal_id},
        }
        body.update(changes)
        return body


async def _folder(gateway: httpx.AsyncClient, headers: Headers, parent_id: str, slug: str) -> str:
    created = await gateway.post(
        FOLDERS,
        json={"parent_id": parent_id, "slug": slug, "display_name": f"Phase 23 {slug}"},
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
    org = await _folder(gateway, admin, str(root["id"]), f"p23-{run}")
    project = await _folder(gateway, admin, org, "finance")
    team = await _folder(gateway, admin, project, "ledger")

    async def persona(prefix: str) -> Persona:
        user = await users.create(prefix)
        return Persona(user=user, principal_id=user.principal_id)

    world = Journey(
        gateway=gateway,
        admin_tokens=_admin_tokens,
        users=users,
        run=run,
        canary=_letters(12),
        org=org,
        project=project,
        team=team,
        editor=await persona("p23ed"),
        steward=await persona("p23st"),
        reader=await persona("p23rd"),
        manager=await persona("p23pm"),
    )
    await _grant(gateway, admin, org, world.steward, "data_steward")
    await _grant(gateway, admin, org, world.manager, "policy_manager")
    await _grant(gateway, admin, team, world.editor, "team_editor")
    await _grant(gateway, admin, team, world.reader, "team_reader")
    yield world
    admin = _bearer(await _admin_tokens.get())
    # The switch is idempotent to clear; a failed step must not leave the Team governed.
    cleared = await gateway.delete(f"{VALIDATION}/folders/{team}/glossary-policy", headers=admin)
    assert cleared.status_code == 204, cleared.text
    # The approved term is deprecated, so no Home page keeps listing it after the run.
    if "term" in world.ids:
        _ok(await gateway.post(f"{GLOSSARY}/terms/{world.ids['term']}/deprecate", headers=admin))


# --- 1. hints, binding and publish ----------------------------------------------------------------


async def test_the_editor_gets_term_hints_and_publishes_a_bound_contract(
    journey: Journey,
) -> None:
    """BIND, MAND-01: an approved term of the Team matches a column of the same name exactly, a
    binding resolves to its pinned spec, and a contract binding the term publishes."""
    j, gw = journey, journey.gateway
    editor, steward = await j.as_(j.editor), await j.as_(j.steward)
    words = (_letters(), _letters())
    j.names["term"] = f"{words[0].capitalize()} {words[1].capitalize()} Amount"
    j.names["column"] = f"{words[0]}_{words[1]}_amount"

    proposed = _ok(
        await gw.post(
            f"{GLOSSARY}/folders/{j.team}/terms",
            json=j.term_body(j.names["term"], j.editor),
            headers=editor,
        ),
        201,
    )
    j.ids["term"] = str(proposed["id"])
    approved = _ok(
        await gw.post(
            f"{GLOSSARY}/proposals/{proposed['proposal']['id']}/approve", json={}, headers=steward
        )
    )
    assert approved["current_version"]["version"] == "1.0", approved

    unmatched = f"{_letters()}_{_letters()}"
    hints = _ok(
        await gw.post(
            f"{GLOSSARY}/term-matches",
            json={
                "folder_id": j.team,
                "columns": [j.names["column"], unmatched],
                "bindings": [{"term_id": j.ids["term"], "major": 1}],
            },
            headers=editor,
        )
    )
    assert [c["column"] for c in hints["columns"]] == [j.names["column"]], hints
    [hit] = hints["columns"][0]["terms"]
    assert (hit["id"], hit["state"], hit["matched_on"]) == (j.ids["term"], "approved", "name")
    [spec] = hints["bindings"]
    assert (spec["status"], spec["version"], spec["state"]) == ("resolved", "1.0", "approved")
    assert (spec["logical_type"], spec["classification"]) == ("string", "internal"), spec

    created = await gw.post(
        f"{CONTRACTS_API}/folders/{j.team}/contracts",
        content=_bound_yaml(
            f"urn:datacontract:phase23:{uuid.uuid4()}", j.canary, j.names["column"], j.ids["term"]
        ),
        headers={**editor, "Content-Type": YAML},
    )
    body = _ok(created, 201)
    j.ids["contract"] = str(body["contract"]["id"])
    draft = body["draft"]
    published = _ok(
        await gw.post(
            f"{CONTRACTS}/{j.ids['contract']}/drafts/{draft['id']}/publish",
            headers={**editor, "If-Match": draft["etag"]},
        ),
        201,
    )
    assert published["semver"] == "1.0.0", published


# --- 2. where used and meanings -------------------------------------------------------------------


async def test_where_used_and_the_meanings_of_the_published_version(journey: Journey) -> None:
    """IMPC-01, IMPC-05: the term's Where used lists the contract with the bound column; a reader
    of the Team gets each bound column's meaning for ``latest`` and for the SemVer."""
    j, gw = journey, journey.gateway
    usage = _ok(
        await gw.get(f"{GLOSSARY}/terms/{j.ids['term']}/usage", headers=await j.as_(j.editor))
    )
    [item] = usage["items"]
    assert (item["contract_id"], item["folder_id"]) == (j.ids["contract"], j.team), usage
    assert item["newest"]["semver"] == "1.0.0", item
    [column] = item["newest"]["columns"]
    assert (column["column"], column["major"], column["resolved_version"]) == (
        j.names["column"],
        1,
        "1.0",
    ), column
    assert usage["next_cursor"] is None, usage

    reader = await j.as_(j.reader)
    for ref in ("latest", "1.0.0"):
        meanings = _ok(
            await gw.get(f"{CONTRACTS}/{j.ids['contract']}/versions/{ref}/meanings", headers=reader)
        )
        assert meanings["semver"] == "1.0.0", meanings
        [binding] = meanings["bindings"]
        assert (binding["term_id"], binding["major"], binding["version"]) == (
            j.ids["term"],
            1,
            "1.0",
        ), binding
        assert (binding["recorded"], binding["state"], binding["available"]) == (
            True,
            "approved",
            True,
        ), binding
        assert binding["column"] == j.names["column"], binding
        assert binding["name"] == j.names["term"], binding
        assert j.canary in binding["meaning"], binding


# --- 3. a breaking change: impact preview, then the owners' updates -------------------------------


async def test_a_breaking_change_previews_its_impact_and_shows_up_as_an_update(
    journey: Journey,
) -> None:
    """IMPC-02, IMPC-04: a pending breaking proposal previews the bound contract; once approved
    the contract's editors see the term as moved on, for the contract and on Home."""
    j, gw = journey, journey.gateway
    editor, steward = await j.as_(j.editor), await j.as_(j.steward)
    change = j.term_body(j.names["term"], j.editor, pii=True)
    proposed = _ok(
        await gw.post(f"{GLOSSARY}/terms/{j.ids['term']}/proposals", json=change, headers=editor),
        201,
    )
    assert proposed["proposal"]["computed_change"] == "breaking", proposed
    version_id = str(proposed["proposal"]["id"])

    impact = _ok(await gw.get(f"{GLOSSARY}/proposals/{version_id}/impact", headers=steward))
    [bound] = impact["bound"]
    assert (bound["contract_id"], bound["semver"]) == (j.ids["contract"], "1.0.0"), impact
    assert [(c["column"], c["major"]) for c in bound["columns"]] == [(j.names["column"], 1)]
    assert impact["new_matches"] == [], impact

    approved = _ok(
        await gw.post(f"{GLOSSARY}/proposals/{version_id}/approve", json={}, headers=steward)
    )
    assert approved["current_version"]["version"] == "2.0", approved
    decided = await gw.get(f"{GLOSSARY}/proposals/{version_id}/impact", headers=steward)
    assert decided.status_code == 409, decided.text
    assert _slug(decided) == "term-proposal-decided"

    updates = _ok(await gw.get(f"{CONTRACTS}/{j.ids['contract']}/glossary-updates", headers=editor))
    assert updates["updates"] == [
        {
            "term_id": j.ids["term"],
            "name": j.names["term"],
            "pinned_major": 1,
            "current_major": 2,
            "state": "superseded",
        }
    ], updates

    found: dict[str, Any] | None = None
    cursor: str | None = None
    for _ in range(20):
        params = {"cursor": cursor} if cursor else {}
        page = _ok(await gw.get(f"{CONTRACTS_API}/glossary-updates", params=params, headers=editor))
        found = next((i for i in page["items"] if i["contract_id"] == j.ids["contract"]), None)
        cursor = page["next_cursor"]
        if found is not None or cursor is None:
            break
    assert found is not None, "the contract is missing from the editor's glossary updates"
    assert found["semver"] == "1.0.0", found
    assert [u["term_id"] for u in found["updates"]] == [j.ids["term"]], found

    # A reader of the Team may not edit the contract, so it has no updates to act on.
    hidden = await gw.get(
        f"{CONTRACTS}/{j.ids['contract']}/glossary-updates", headers=await j.as_(j.reader)
    )
    assert hidden.status_code in (403, 404), hidden.text


# --- 4. candidates: upload, detect, fix, merge, dismiss, promote ----------------------------------


async def test_uploaded_columns_become_candidates_a_steward_decides(
    journey: Journey, wait_for: Callable[..., Awaitable[Any]]
) -> None:
    """DETC-01 to DETC-04: a dry run lists a bad row and stores nothing; the real upload of two
    tables wakes the detector; three look-alike pairs become candidates only curators see; the
    steward fixes a meaning, merges, dismisses and promotes to a Proposed term."""
    j, gw = journey, journey.gateway
    steward = await j.as_(j.steward)
    pairs = [(_letters(), _letters()) for _ in range(3)]
    keys = [f"{a} {b}" for a, b in pairs]
    rows: list[dict[str, str]] = []
    for a, b in pairs:
        rows.append({"table": f"crm{j.run}.accounts", "column": f"{a}_{b}", "type": "varchar(64)"})
        rows.append(
            {
                "table": f"erp{j.run}.orders",
                "column": f"{a.capitalize()}{b.capitalize()}",
                "type": "text",
            }
        )
    url = f"{GLOSSARY}/folders/{j.team}/candidate-sources"
    headers = {**steward, "Content-Type": "application/json"}

    bad = [*rows, {"table": f"crm{j.run}.accounts", "column": "=HYPERLINK", "type": "text"}]
    checked = _ok(await gw.post(url, content=json.dumps(bad).encode(), headers=headers))
    assert (checked["dry_run"], checked["rows"], checked["ready"]) == (True, 7, 6), checked
    assert (checked["added"], checked["upload_id"]) == (0, None), checked
    assert [e["row"] for e in checked["errors"]] == [7], checked
    assert "HYPERLINK" not in json.dumps(checked)

    stored = _ok(
        await gw.post(
            url, params={"dry_run": "false"}, content=json.dumps(rows).encode(), headers=headers
        ),
        201,
    )
    assert (stored["dry_run"], stored["added"], stored["errors"]) == (False, 6, []), stored
    assert stored["upload_id"], stored

    async def detected() -> dict[str, dict[str, Any]] | None:
        page = await gw.get(
            f"{GLOSSARY}/candidates",
            params={"partition_folder_id": j.org, "limit": 100},
            headers=steward,
        )
        assert page.status_code == 200, page.text
        by_key = {tuple(i["sample_keys"]): i for i in page.json()["items"]}
        if all((key,) in by_key for key in keys):
            return {key: by_key[(key,)] for key in keys}
        return None

    found = await wait_for(detected, DETECT_WAIT_S, interval_s=2.0, description="the candidates")
    first, second, third = (str(found[key]["id"]) for key in keys)
    assert all(found[key]["partition_folder_id"] == j.org for key in keys), found
    assert all(found[key]["state"] == "open" for key in keys), found

    # Upload evidence is for curators only: the Team reader sees none of these candidates.
    seen = _ok(
        await gw.get(
            f"{GLOSSARY}/candidates",
            params={"partition_folder_id": j.org},
            headers=await j.as_(j.reader),
        )
    )
    assert not {first, second, third} & {i["id"] for i in seen["items"]}, seen

    detail = _ok(await gw.get(f"{GLOSSARY}/candidates/{first}", headers=steward))
    assert (detail["can_act"], detail["meaning"]) == (True, None), detail
    assert {e["source"] for e in detail["evidence"]} == {"upload"}, detail
    assert {e["table_name"] for e in detail["evidence"]} == {
        f"crm{j.run}.accounts",
        f"erp{j.run}.orders",
    }, detail

    a, b = pairs[0]
    name = f"{a.capitalize()} {b.capitalize()}"
    fixed = _ok(
        await gw.patch(
            f"{GLOSSARY}/candidates/{first}",
            json={
                "name": name,
                "definition": f"The {a} of a {b}, journey {j.canary}.",
                "logical_type": "string",
            },
            headers=steward,
        )
    )
    assert fixed["meaning"] == {
        "name": name,
        "definition": f"The {a} of a {b}, journey {j.canary}.",
        "logical_type": "string",
    }, fixed

    merged = _ok(
        await gw.post(
            f"{GLOSSARY}/candidates/{second}/merge",
            json={"into_candidate_id": third},
            headers=steward,
        )
    )
    assert merged["id"] == third, merged
    assert set(merged["sample_keys"]) == {keys[1], keys[2]}, merged

    dismissed = _ok(
        await gw.post(
            f"{GLOSSARY}/candidates/{third}/dismiss",
            json={"reason": f"Not a business term, journey {j.canary}."},
            headers=steward,
        )
    )
    assert dismissed["state"] == "dismissed", dismissed
    again = await gw.post(
        f"{GLOSSARY}/candidates/{third}/dismiss", json={"reason": "again"}, headers=steward
    )
    assert again.status_code == 409, again.text
    assert _slug(again) == "candidate-closed"

    promoted = _ok(
        await gw.post(
            f"{GLOSSARY}/candidates/{first}/promote",
            json={
                "folder_id": j.team,
                "name": name,
                "meaning": f"The {a} of a {b}, journey {j.canary}.",
                "logical_type": "string",
                "classification": "internal",
                "pii": False,
                "owner": {"type": "user", "id": j.steward.principal_id},
            },
            headers=steward,
        ),
        201,
    )
    assert promoted["candidate_id"] == first, promoted
    after = _ok(await gw.get(f"{GLOSSARY}/candidates/{first}", headers=steward))
    assert (after["state"], after["term_id"]) == ("promoted", promoted["term_id"]), after
    term = _ok(await gw.get(f"{GLOSSARY}/terms/{promoted['term_id']}", headers=steward))
    assert (term["state"], term["folder_id"]) == ("proposed", j.team), term

    # Withdrawn, so the promoted proposal does not wait in every approver's queue after the run.
    withdrawn = _ok(
        await gw.post(f"{GLOSSARY}/proposals/{promoted['version_id']}/withdraw", headers=steward)
    )
    assert withdrawn["state"] == "withdrawn", withdrawn


# --- 5. the folder's glossary switch --------------------------------------------------------------


async def test_a_policy_manager_sets_and_clears_the_teams_glossary_switch(
    journey: Journey,
) -> None:
    """MAND-02, MAND-03: a reader reads the switch; a Policy Manager turns on ``every`` for the
    Team (the strongest level, so no folder above can refuse it as weaker), the reader sees it
    as the Team's own row, the reader may not change it, and the manager clears it."""
    j, gw = journey, journey.gateway
    url = f"{VALIDATION}/folders/{j.team}/glossary-policy"
    reader, manager = await j.as_(j.reader), await j.as_(j.manager)

    before = _ok(await gw.get(url, headers=reader))
    assert (before["folder_id"], before["own"]) == (j.team, None), before

    refused = await gw.put(url, json={"mode": "every"}, headers=reader)
    assert refused.status_code == 403, refused.text

    set_ = _ok(await gw.put(url, json={"mode": "every"}, headers=manager))
    own = set_["own"]
    assert (own["folder_id"], own["mode"], own["revision"]) == (j.team, "every", 1), set_
    assert own["updated_by"] == j.manager.principal_id, set_
    assert own["every_enforce_at"] is not None, set_
    assert set_["effective"]["mode"] == "every", set_
    assert set_["effective"]["every"]["active"] is True, set_

    read = _ok(await gw.get(url, headers=reader))
    assert read["own"]["mode"] == "every", read

    cleared = await gw.delete(url, headers=manager)
    assert cleared.status_code == 204, cleared.text
    after = _ok(await gw.get(url, headers=reader))
    assert after["own"] is None, after
