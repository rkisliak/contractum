"""Glossary term visibility in lists and single reads equals the access oracle (GLOS-04).

Hypothesis draws a folder tree (ROOT, 1-3 Organizations of 1-2 Projects of 1-2 Teams), block
flags on Organizations and Teams, up to eight grants of every role at every level to three users,
and up to twelve terms in every state at random folders, ROOT included. For each user the
contracts app answers ``GET /api/v1/glossary/terms?state=any`` (every page) and
``GET /api/v1/glossary/terms/{id}`` for every term, and both must equal the oracle:

* an approved or deprecated term is visible iff its folder is in
  ``ancestors_or_self(folders where the user holds glossary:read-approved)``, so lower folders see
  the terms of their Project, Organization and ROOT whatever the block flags say;
* any other term iff its folder is one where the user holds ``glossary:read``.

``letters`` must equal the first letters of that set. Each example runs twice: once with
``OracleAuthorizer`` (exact folder sets) and once with identity's own ``LocalAuthorizer`` over the
same tree and grants in a migrated identity database, whose compact scopes (``all`` with excluded
subtrees) exercise the other half of ``scope_clause``. Identity's tables are seeded by SQL, so
level binding is bypassed on purpose, as in identity's oracle suites.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import psycopg
import pytest
from dc_auth.authorizer import Authorizer
from dc_auth.issuers import AuthSettings
from dc_auth.oracle import Grant, Tree, TreeFolder, ancestors_outside, folders_with
from dc_auth.roles import Role
from dc_auth.testing import FakeIssuer, OracleAuthorizer
from dc_contracts.glossary.models import TERM_STATES
from dc_contracts.main import create_contracts_app
from dc_contracts.migrate import SCRIPT_LOCATION, VERSION_TABLE
from dc_contracts.settings import ContractsSettings
from dc_core.db import make_async_engine, make_session_factory
from dc_core.migrations import run_alembic
from dc_identity.authz import LocalAuthorizer
from dc_identity.migrate import SCRIPT_LOCATION as IDENTITY_SCRIPTS
from dc_identity.migrate import VERSION_TABLE as IDENTITY_VERSION_TABLE
from dc_odcs.terms import name_initial, normalise_name
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytestmark = pytest.mark.integration

_HEALTH = [HealthCheck.function_scoped_fixture, HealthCheck.too_slow]
# The budget of the other oracle suites: 40 examples locally, 150 under HYPOTHESIS_PROFILE=ci.
_EXAMPLES = 150 if os.environ.get("HYPOTHESIS_PROFILE") == "ci" else 40

GLOSSARY = "/api/v1/glossary"
USERS = ("u1", "u2", "u3")
ROLES = tuple(str(role) for role in Role if role != Role.NOTIFIER)
PUBLISHED = frozenset({"approved", "deprecated"})
# The version row behind a term in each state (a deprecated term keeps its approved version).
VERSION_STATE = {
    "proposed": "proposed",
    "approved": "approved",
    "deprecated": "approved",
    "rejected": "rejected",
    "withdrawn": "withdrawn",
}
# Names whose first letters cover A-Z, "#" (a digit) and an accented letter folded to E.
NAME_STEMS = ("Account", "Balance", "Customer", "Zone", "1st Party", "Émission", "Order")
PAGE = 4
# A released term points at its approved version; a never-approved one at its newest version.
CURRENT_POINTER = "UPDATE glossary_term SET current_version_id = %s WHERE id = %s"
LATEST_POINTER = "UPDATE glossary_term SET latest_version_id = %s WHERE id = %s"


@dataclass(frozen=True)
class TermSpec:
    folder: int  # index into the scenario's folders
    state: str
    stem: int


@dataclass(frozen=True)
class Scenario:
    shape: tuple[tuple[int, ...], ...]  # per Organization: Teams per Project
    blocks: frozenset[int]
    grants: tuple[tuple[int, str, str], ...]  # (folder index, user, role)
    terms: tuple[TermSpec, ...]

    def folders(self) -> tuple[tuple[str, int | None, str], ...]:
        """``(kind, parent index, path)`` per folder, parents first."""
        out: list[tuple[str, int | None, str]] = [("root", None, "root")]
        for o, projects in enumerate(self.shape):
            org = len(out)
            out.append(("organization", 0, f"root.o{o}"))
            for p, teams in enumerate(projects):
                project = len(out)
                out.append(("project", org, f"root.o{o}.p{p}"))
                out.extend(("team", project, f"root.o{o}.p{p}.t{t}") for t in range(teams))
        return tuple(out)


@st.composite
def scenarios(draw: st.DrawFn) -> Scenario:
    shape = tuple(
        tuple(draw(st.integers(1, 2)) for _ in range(draw(st.integers(1, 2))))
        for _ in range(draw(st.integers(1, 3)))
    )
    kinds = [kind for kind, _, _ in Scenario(shape, frozenset(), (), ()).folders()]
    blockable = [i for i, kind in enumerate(kinds) if kind in ("organization", "team")]
    folders = st.integers(0, len(kinds) - 1)
    grants = draw(
        st.lists(
            st.tuples(
                st.one_of(st.just(0), folders), st.sampled_from(USERS), st.sampled_from(ROLES)
            ),
            unique=True,
            max_size=8,
        )
    )
    terms = draw(
        st.lists(
            st.builds(
                TermSpec,
                folder=st.one_of(st.just(0), folders),
                state=st.sampled_from(TERM_STATES),
                stem=st.integers(0, len(NAME_STEMS) - 1),
            ),
            max_size=12,
        )
    )
    return Scenario(
        shape,
        draw(st.frozensets(st.sampled_from(blockable))),
        tuple(sorted(grants)),
        tuple(terms),
    )


@dataclass
class Loaded:
    tree: Tree
    blocks: frozenset[uuid.UUID]
    grants: tuple[Grant, ...]
    # term id -> (folder id, state, name)
    terms: dict[uuid.UUID, tuple[uuid.UUID, str, str]]


@dataclass(frozen=True)
class Databases:
    identity: str
    contracts: str


def _sync_url(db_url: str) -> str:
    return db_url.replace("postgresql+psycopg://", "postgresql://")


@pytest.fixture
def dbs(fresh_db_url: str, second_db_url: str) -> Iterator[Databases]:
    run_alembic(
        script_location=IDENTITY_SCRIPTS,
        version_table=IDENTITY_VERSION_TABLE,
        url=fresh_db_url,
        command="upgrade",
    )
    run_alembic(
        script_location=SCRIPT_LOCATION,
        version_table=VERSION_TABLE,
        url=second_db_url,
        command="upgrade",
    )
    yield Databases(identity=fresh_db_url, contracts=second_db_url)


def load(dbs: Databases, scenario: Scenario) -> Loaded:
    """Replace identity's tree and grants and the contracts glossary with ``scenario``."""
    folders = scenario.folders()
    ids = [uuid.uuid4() for _ in folders]
    audit = ("system:test", "system:test")
    with psycopg.connect(_sync_url(dbs.identity), autocommit=True) as conn:
        conn.execute("TRUNCATE folder, role_assignments, group_members, local_groups CASCADE")
        for index, (kind, parent, path) in enumerate(folders):
            conn.execute(
                "INSERT INTO folder (id, parent_id, kind, slug, display_name, path, "
                "block_inheritance, created_by, updated_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    ids[index],
                    None if parent is None else ids[parent],
                    kind,
                    path.rsplit(".", 1)[-1],
                    path,
                    path,
                    index in scenario.blocks,
                    *audit,
                ),
            )
        for index, user, role in scenario.grants:
            conn.execute(
                "INSERT INTO role_assignments (folder_id, principal_type, principal_id, role, "
                "created_by, updated_by) VALUES (%s, 'user', %s, %s, %s, %s)",
                (ids[index], f"fake:{user}", role, *audit),
            )
    tree = Tree(
        {
            ids[i]: TreeFolder(ids[i], None if parent is None else ids[parent], kind)
            for i, (kind, parent, _) in enumerate(folders)
        }
    )
    terms: dict[uuid.UUID, tuple[uuid.UUID, str, str]] = {}
    with psycopg.connect(_sync_url(dbs.contracts), autocommit=True) as conn:
        conn.execute("TRUNCATE glossary_term_key, glossary_term_version, glossary_term CASCADE")
        for n, spec in enumerate(scenario.terms):
            term_id, version_id, folder_id = uuid.uuid4(), uuid.uuid4(), ids[spec.folder]
            chain = list(tree.chain(folder_id))
            name = f"{NAME_STEMS[spec.stem]} {n}"
            conn.execute(
                "INSERT INTO glossary_term (id, folder_id, ancestor_ids, organization_id, state, "
                "name, name_key, initial, created_by, updated_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    term_id,
                    folder_id,
                    chain,
                    chain[1] if len(chain) > 1 else None,
                    spec.state,
                    name,
                    normalise_name(name),
                    name_initial(name),
                    *audit,
                ),
            )
            conn.execute(
                "INSERT INTO glossary_term_version (id, term_id, name, meaning, logical_type, "
                "classification, pii, owner_type, owner_id, major, minor, state, content_sha256, "
                "change_type, computed_change, proposed_by, created_by, updated_by) VALUES "
                "(%s, %s, %s, 'm', 'string', 'internal', false, 'user', 'fake:owner', 1, 0, %s, "
                "'0', 'new', 'new', 'fake:owner', %s, %s)",
                (version_id, term_id, name, VERSION_STATE[spec.state], *audit),
            )
            conn.execute(
                CURRENT_POINTER if spec.state in PUBLISHED else LATEST_POINTER,
                (version_id, term_id),
            )
            terms[term_id] = (folder_id, spec.state, name)
    grants = tuple(
        Grant(ids[index], "user", f"fake:{user}", role) for index, user, role in scenario.grants
    )
    return Loaded(tree, frozenset(ids[i] for i in scenario.blocks), grants, terms)


def oracle(loaded: Loaded, user: str) -> frozenset[uuid.UUID]:
    """The terms ``user`` may see according to ``dc_auth.oracle`` alone."""
    grantees = {("user", f"fake:{user}")}
    approved = folders_with(
        loaded.tree, loaded.blocks, loaded.grants, grantees, "glossary:read-approved"
    )
    reads = folders_with(loaded.tree, loaded.blocks, loaded.grants, grantees, "glossary:read")
    ancestors_or_self = approved | ancestors_outside(loaded.tree, approved)
    return frozenset(
        term_id
        for term_id, (folder_id, state, _) in loaded.terms.items()
        if (folder_id in ancestors_or_self if state in PUBLISHED else folder_id in reads)
    )


async def answers(
    client: httpx.AsyncClient, token: str, loaded: Loaded
) -> tuple[frozenset[uuid.UUID], list[str], frozenset[uuid.UUID]]:
    """(ids listed over every page, letters, ids a single read answers 200 for)."""
    headers = {"Authorization": f"Bearer {token}"}
    listed: list[uuid.UUID] = []
    letters: list[str] | None = None
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"state": "any", "limit": PAGE}
        if cursor is not None:
            params["cursor"] = cursor
        response = await client.get(f"{GLOSSARY}/terms", params=params, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert letters is None or body["letters"] == letters  # the same on every page
        letters = body["letters"]
        listed.extend(uuid.UUID(item["id"]) for item in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(listed) == len(set(listed)), "a page repeated a term"
    readable: set[uuid.UUID] = set()
    for term_id in loaded.terms:
        single = await client.get(f"{GLOSSARY}/terms/{term_id}", headers=headers)
        assert single.status_code in (200, 404), single.text
        if single.status_code == 200:
            readable.add(term_id)
    return frozenset(listed), letters or [], frozenset(readable)


async def check(dbs: Databases, issuer: FakeIssuer, scenario: Scenario) -> None:
    loaded = load(dbs, scenario)
    identity_engine = make_async_engine(dbs.identity)
    app = create_contracts_app(
        ContractsSettings.model_validate(
            {
                "database_url": dbs.contracts,
                "notify_worker_enabled": False,
                "sunset_scheduler_enabled": False,
                "webhook_host_seed_enabled": False,
            }
        ),
        AuthSettings(issuers=[issuer.issuer_config()]),
    )
    try:
        local = LocalAuthorizer(make_session_factory(identity_engine))
        exact = OracleAuthorizer(loaded.tree, blocks=loaded.blocks, grants=loaded.grants)
        authorizers: tuple[Authorizer, ...] = (exact, local)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                for authorizer in authorizers:
                    app.state.authorizer_factory = lambda _request, a=authorizer: a
                    for user in USERS:
                        want = oracle(loaded, user)
                        listed, letters, readable = await answers(client, issuer.mint(user), loaded)
                        where = (type(authorizer).__name__, user, scenario)
                        assert listed == want, where
                        assert readable == want, where
                        initials = {name_initial(loaded.terms[t][2]) for t in want}
                        assert letters == sorted(initials), where
    finally:
        await identity_engine.dispose()


@settings(deadline=None, max_examples=_EXAMPLES, suppress_health_check=_HEALTH)
@given(scenarios())
def test_list_and_single_reads_equal_the_oracle(
    dbs: Databases, fake_issuer: FakeIssuer, scenario: Scenario
) -> None:
    asyncio.run(check(dbs, fake_issuer, scenario))


# ---- named scenario -------------------------------------------------------------------------
# One chain plus a sibling Team: 0 ROOT, 1 Organization, 2 Project, 3 Team, 4 sibling Team.
ONE_CHAIN = ((2,),)


def test_a_team_reader_under_block_flags_sees_every_ancestor_term(
    dbs: Databases, fake_issuer: FakeIssuer
) -> None:
    approved = tuple(TermSpec(folder, "approved", folder) for folder in range(5))
    pending = (TermSpec(3, "proposed", 2), TermSpec(0, "deprecated", 6))
    scenario = Scenario(
        ONE_CHAIN,
        frozenset({1, 3}),  # blocked Organization and Team
        (
            (3, "u1", "team_reader"),
            (3, "u2", "team_editor"),
            (0, "u3", "global_reader"),
        ),
        approved + pending,
    )
    asyncio.run(check(dbs, fake_issuer, scenario))
    loaded = load(dbs, scenario)
    by_name = {name: term_id for term_id, (_, _, name) in loaded.terms.items()}
    # The Team reader: ROOT, Organization, Project and its own Team, never the sibling Team or the
    # proposal; the deprecated ROOT term too.
    assert {loaded.terms[t][2] for t in oracle(loaded, "u1")} == {
        "Account 0",
        "Balance 1",
        "Customer 2",
        "Zone 3",
        "Order 6",
    }
    # The editor of the Team also reads the Team's proposal.
    assert by_name["Customer 5"] in oracle(loaded, "u2")
    # The global reader's ROOT grant stops at the blocked Organization.
    assert {loaded.terms[t][2] for t in oracle(loaded, "u3")} == {"Account 0", "Order 6"}
