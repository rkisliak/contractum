"""Where used equals the access oracle and never reveals a hidden contract (IMPC-01, T-22-20/21).

Hypothesis draws a folder tree (ROOT, 1-3 Organizations of 1-2 Projects of 1-2 Teams), block
flags, up to eight grants of every role to three users and up to ten contracts at random folders
that bind one approved ROOT term: published, only unpublished, soft-deleted, or bound to another
term. For each user ``GET /api/v1/glossary/terms/{term_id}/usage`` (every page of two) must list
exactly the published bound contracts in the user's ``contract:read-published`` folders, with no
total; a user who may not read the term gets the same 404 as for an unknown term. Each example
runs with ``OracleAuthorizer`` (exact folder sets) and identity's ``LocalAuthorizer`` (compact
scopes with excluded subtrees), as in ``test_glossary_visibility_property.py``. Rows are seeded
by SQL so an example costs no publish.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest
from dc_auth.authorizer import Authorizer, FolderScope
from dc_auth.issuers import AuthSettings
from dc_auth.oracle import Grant, Tree, TreeFolder, folders_with
from dc_auth.roles import Role
from dc_auth.testing import FakeIssuer, OracleAuthorizer
from dc_contracts.glossary.usage import MAX_OLDER_VERSIONS, where_used_page
from dc_contracts.main import create_contracts_app
from dc_contracts.migrate import SCRIPT_LOCATION, VERSION_TABLE
from dc_contracts.settings import ContractsSettings
from dc_core.db import make_async_engine, make_session_factory
from dc_core.migrations import run_alembic
from dc_identity.authz import LocalAuthorizer
from dc_identity.migrate import SCRIPT_LOCATION as IDENTITY_SCRIPTS
from dc_identity.migrate import VERSION_TABLE as IDENTITY_VERSION_TABLE
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytestmark = pytest.mark.integration

_HEALTH = [HealthCheck.function_scoped_fixture, HealthCheck.too_slow]
_EXAMPLES = 150 if os.environ.get("HYPOTHESIS_PROFILE") == "ci" else 40

GLOSSARY = "/api/v1/glossary"
USERS = ("u1", "u2", "u3")
ROLES = tuple(str(role) for role in Role if role != Role.NOTIFIER)
KINDS = ("published", "unpublished", "deleted", "other-term")
PAGE = 2
AUDIT = ("system:test", "system:test")


@dataclass(frozen=True)
class ContractSpec:
    folder: int
    kind: str
    versions: int


@dataclass(frozen=True)
class Scenario:
    shape: tuple[tuple[int, ...], ...]
    blocks: frozenset[int]
    grants: tuple[tuple[int, str, str], ...]
    contracts: tuple[ContractSpec, ...]

    def folders(self) -> tuple[tuple[str, int | None, str], ...]:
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
    contracts = draw(
        st.lists(
            st.builds(
                ContractSpec,
                folder=folders,
                kind=st.sampled_from(KINDS),
                versions=st.integers(1, 3),
            ),
            max_size=10,
        )
    )
    return Scenario(
        shape,
        draw(st.frozensets(st.sampled_from(blockable))),
        tuple(sorted(grants)),
        tuple(contracts),
    )


@dataclass
class Loaded:
    tree: Tree
    blocks: frozenset[uuid.UUID]
    grants: tuple[Grant, ...]
    term_id: uuid.UUID
    # contract id -> (folder id, kind)
    contracts: dict[uuid.UUID, tuple[uuid.UUID, str]]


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


def insert_term(conn: psycopg.Connection[Any], folder_id: uuid.UUID, name: str) -> uuid.UUID:
    """An approved term with version 1.0 in ``folder_id`` (seeded at ROOT here)."""
    term_id, version_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "INSERT INTO glossary_term (id, folder_id, ancestor_ids, organization_id, state, name, "
        "name_key, initial, created_by, updated_by) "
        "VALUES (%s, %s, %s, NULL, 'approved', %s, %s, %s, %s, %s)",
        (term_id, folder_id, [folder_id], name, name.lower(), name[0].upper(), *AUDIT),
    )
    conn.execute(
        "INSERT INTO glossary_term_version (id, term_id, name, meaning, logical_type, "
        "classification, pii, owner_type, owner_id, major, minor, state, content_sha256, "
        "change_type, computed_change, proposed_by, created_by, updated_by) VALUES "
        "(%s, %s, %s, 'm', 'string', 'internal', false, 'user', 'fake:owner', 1, 0, 'approved', "
        "'0', 'new', 'new', 'fake:owner', %s, %s)",
        (version_id, term_id, name, *AUDIT),
    )
    conn.execute(
        "UPDATE glossary_term SET current_version_id = %s WHERE id = %s", (version_id, term_id)
    )
    return term_id


def insert_contract(
    conn: psycopg.Connection[Any],
    tree: Tree,
    folder_id: uuid.UUID,
    term_id: uuid.UUID,
    *,
    versions: int,
    state: str = "published",
    deleted: bool = False,
) -> uuid.UUID:
    """A contract with ``versions`` versions in ``state`` that each bind ``term_id`` once."""
    with conn.transaction():
        return _insert_contract(conn, tree, folder_id, term_id, versions, state, deleted)


def _insert_contract(
    conn: psycopg.Connection[Any],
    tree: Tree,
    folder_id: uuid.UUID,
    term_id: uuid.UUID,
    versions: int,
    state: str,
    deleted: bool,
) -> uuid.UUID:
    chain = list(tree.chain(folder_id))
    organization = chain[1] if len(chain) > 1 else chain[0]
    contract_id = uuid.uuid4()
    conn.execute(
        "INSERT INTO contract (id, folder_id, ancestor_ids, organization_id, odcs_id, deleted_at, "
        "deleted_by, created_by, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            contract_id,
            folder_id,
            chain,
            organization,
            f"urn:wu:{contract_id.hex}",
            datetime.now(UTC) if deleted else None,
            "system:test" if deleted else None,
            *AUDIT,
        ),
    )
    start = datetime(2026, 1, 1, tzinfo=UTC)
    latest: uuid.UUID | None = None
    for n in range(versions):
        version_id = uuid.uuid4()
        published_at = start + timedelta(days=n)
        conn.execute(
            "INSERT INTO contract_version (id, contract_id, version_no, state, odcs_api_version, "
            "raw_document, media_type, content_sha256, size_bytes, document, name, semver, "
            "semver_major, semver_minor, semver_patch, semver_prerelease, published_at, "
            "published_by, unpublished_at, is_latest, created_by, updated_by) VALUES (%s, %s, %s, "
            "%s, 'v3.2.0', '\\x00'::bytea, 'application/yaml', 'x', 1, '{}'::jsonb, 'Orders', "
            "%s, 1, %s, 0, '', %s, 'system:test', %s, %s, %s, %s)",
            (
                version_id,
                contract_id,
                n + 1,
                state,
                f"1.{n}.0",
                n,
                published_at,
                published_at if state == "unpublished" else None,
                state == "published" and n == versions - 1,
                *AUDIT,
            ),
        )
        conn.execute(
            "INSERT INTO contract_term_binding (contract_id, version_id, folder_id, ancestor_ids, "
            "organization_id, term_id, term_major, resolved_version, pointer, property_pointer, "
            "column_name, backfilled, created_by, updated_by) VALUES (%s, %s, %s, %s, %s, %s, 1, "
            "'1.0', '/schema/0/properties/0/authoritativeDefinitions/0/url', "
            "'/schema/0/properties/0', 'total', false, %s, %s)",
            (contract_id, version_id, folder_id, chain, organization, term_id, *AUDIT),
        )
        if state == "published":
            latest = version_id
    if latest is not None:
        conn.execute(
            "UPDATE contract SET latest_version_id = %s WHERE id = %s", (latest, contract_id)
        )
    return contract_id


def load(dbs: Databases, scenario: Scenario) -> Loaded:
    folders = scenario.folders()
    ids = [uuid.uuid4() for _ in folders]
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
                    *AUDIT,
                ),
            )
        for index, user, role in scenario.grants:
            conn.execute(
                "INSERT INTO role_assignments (folder_id, principal_type, principal_id, role, "
                "created_by, updated_by) VALUES (%s, 'user', %s, %s, %s, %s)",
                (ids[index], f"fake:{user}", role, *AUDIT),
            )
    tree = Tree(
        {
            ids[i]: TreeFolder(ids[i], None if parent is None else ids[parent], kind)
            for i, (kind, parent, _) in enumerate(folders)
        }
    )
    contracts: dict[uuid.UUID, tuple[uuid.UUID, str]] = {}
    with psycopg.connect(_sync_url(dbs.contracts), autocommit=True) as conn:
        conn.execute(
            "TRUNCATE contract_term_binding, contract_version, contract, glossary_term_key, "
            "glossary_term_version, glossary_term CASCADE"
        )
        term_id = insert_term(conn, ids[0], "Order Total")
        other = insert_term(conn, ids[0], "Order Count")
        for spec in scenario.contracts:
            folder_id = ids[spec.folder]
            contract_id = insert_contract(
                conn,
                tree,
                folder_id,
                other if spec.kind == "other-term" else term_id,
                versions=spec.versions,
                state="unpublished" if spec.kind == "unpublished" else "published",
                deleted=spec.kind == "deleted",
            )
            contracts[contract_id] = (folder_id, spec.kind)
    grants = tuple(
        Grant(ids[index], "user", f"fake:{user}", role) for index, user, role in scenario.grants
    )
    return Loaded(tree, frozenset(ids[i] for i in scenario.blocks), grants, term_id, contracts)


def oracle(loaded: Loaded, user: str) -> tuple[bool, frozenset[uuid.UUID], frozenset[uuid.UUID]]:
    """(may read the ROOT term, the contracts Where used must list, the readable folders)."""
    grantees = {("user", f"fake:{user}")}

    def with_permission(permission: str) -> frozenset[uuid.UUID]:
        return frozenset(
            folders_with(loaded.tree, loaded.blocks, loaded.grants, grantees, permission)
        )

    root = loaded.tree.root_id
    sees_term = bool(with_permission("glossary:read-approved")) or root in with_permission(
        "glossary:read"
    )
    readable = with_permission("contract:read-published")
    listed = frozenset(
        contract_id
        for contract_id, (folder_id, kind) in loaded.contracts.items()
        if kind == "published" and folder_id in readable
    )
    return sees_term, listed, readable


async def pages(
    client: httpx.AsyncClient, token: str, term_id: uuid.UUID
) -> httpx.Response | list[Any]:
    """Every item over every page, or the first non-200 answer."""
    headers = {"Authorization": f"Bearer {token}"}
    items: list[Any] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"limit": PAGE}
        if cursor is not None:
            params["cursor"] = cursor
        response = await client.get(
            f"{GLOSSARY}/terms/{term_id}/usage", params=params, headers=headers
        )
        if response.status_code != 200:
            return response
        body = response.json()
        assert set(body) == {"items", "next_cursor"}, "a usage page carries no total or count"
        items.extend(body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            return items


def same_problem(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Two problems alike in everything but the per-request ``instance`` and request id."""
    keys = ("type", "title", "status", "detail")
    return all(a.get(key) == b.get(key) for key in keys) and set(a) == set(b)


def app_for(dbs: Databases, issuer: FakeIssuer) -> Any:
    return create_contracts_app(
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


async def check(dbs: Databases, issuer: FakeIssuer, scenario: Scenario) -> None:
    loaded = load(dbs, scenario)
    identity_engine = make_async_engine(dbs.identity)
    app = app_for(dbs, issuer)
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
                        token = issuer.mint(user)
                        sees_term, want, readable = oracle(loaded, user)
                        where = (type(authorizer).__name__, user, scenario)
                        unknown = await pages(client, token, uuid.uuid4())
                        assert isinstance(unknown, httpx.Response), where
                        assert unknown.status_code == 404, where
                        answer = await pages(client, token, loaded.term_id)
                        if not sees_term:
                            # Hidden is indistinguishable from unknown.
                            assert isinstance(answer, httpx.Response), where
                            assert answer.status_code == 404, where
                            assert same_problem(answer.json(), unknown.json()), where
                            continue
                        assert isinstance(answer, list), where
                        listed = [uuid.UUID(item["contract_id"]) for item in answer]
                        assert len(listed) == len(set(listed)), ("a page repeated", where)
                        assert listed == sorted(listed), where
                        assert frozenset(listed) == want, where
                        for item in answer:
                            assert uuid.UUID(item["folder_id"]) in readable, where
    finally:
        await identity_engine.dispose()


@settings(deadline=None, max_examples=_EXAMPLES, suppress_health_check=_HEALTH)
@given(scenarios())
def test_where_used_equals_the_oracle(
    dbs: Databases, fake_issuer: FakeIssuer, scenario: Scenario
) -> None:
    asyncio.run(check(dbs, fake_issuer, scenario))


# ---- named scenarios ------------------------------------------------------------------------
# 0 ROOT, 1 Organization A, 2 Project, 3 Team, 4 Organization B, 5 Project, 6 Team.
TWO_ORGS = ((1,), (1,))


def test_a_root_term_shows_only_the_usage_inside_the_callers_organization(
    dbs: Databases, fake_issuer: FakeIssuer
) -> None:
    scenario = Scenario(
        TWO_ORGS,
        frozenset(),
        ((3, "u1", "team_reader"), (0, "u2", "global_reader")),
        (ContractSpec(3, "published", 1), ContractSpec(6, "published", 2)),
    )
    asyncio.run(check(dbs, fake_issuer, scenario))
    loaded = load(dbs, scenario)
    sees, listed, _ = oracle(loaded, "u1")
    assert sees and len(listed) == 1  # Organization B's contract never shows
    assert len(oracle(loaded, "u2")[1]) == 2


def test_the_newest_version_comes_first_and_older_versions_are_capped(
    dbs: Databases, fake_issuer: FakeIssuer
) -> None:
    scenario = Scenario(((1,),), frozenset(), (), ())
    loaded = load(dbs, scenario)
    team = next(f.id for f in loaded.tree.folders.values() if f.kind == "team")
    total = MAX_OLDER_VERSIONS + 3
    with psycopg.connect(_sync_url(dbs.contracts), autocommit=True) as conn:
        many = insert_contract(conn, loaded.tree, team, loaded.term_id, versions=total)
        few = insert_contract(conn, loaded.tree, team, loaded.term_id, versions=2)

    async def run() -> None:
        engine = make_async_engine(dbs.contracts)
        try:
            async with make_session_factory(engine)() as session:
                page = await where_used_page(
                    session, loaded.term_id, FolderScope(all=True), None, 10
                )
                empty = await where_used_page(
                    session, loaded.term_id, FolderScope(all=False), None, 10
                )
        finally:
            await engine.dispose()
        assert empty.items == [] and empty.next_cursor is None
        by_id = {item.contract_id: item for item in page.items}
        assert by_id[many].newest.semver == f"1.{total - 1}.0"
        assert len(by_id[many].older) == MAX_OLDER_VERSIONS
        assert by_id[many].older[0].semver == f"1.{total - 2}.0"
        assert by_id[many].more_versions is True
        assert [c.column for c in by_id[many].newest.columns] == ["total"]
        assert by_id[many].newest.columns[0].resolved_version == "1.0"
        assert by_id[few].newest.semver == "1.1.0"
        assert [o.semver for o in by_id[few].older] == ["1.0.0"]
        assert by_id[few].more_versions is False

    asyncio.run(run())
